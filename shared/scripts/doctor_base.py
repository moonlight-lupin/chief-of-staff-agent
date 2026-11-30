#!/usr/bin/env python3
"""Chief-of-staff plugin doctor — health check.

Usage:
    python doctor.py                    # text report
    python doctor.py --json             # JSON report
    python doctor.py --fix              # attempt fixes
"""

from __future__ import annotations

import argparse
import contextlib
import io
import importlib.util
import json
import os

import plugin_secrets
import ipaddress
import py_compile
import shutil
import socket
import subprocess
import sys
import urllib.request
import urllib.error
from urllib.parse import urlparse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

try:
    import yaml  # type: ignore
except Exception as exc:  # pragma: no cover
    raise RuntimeError("PyYAML is required for doctor.py") from exc

from config_loader import (
    get_hermes_home,
    is_default_assistant_name,
    load_config,
    load_dotenv_file,
    validate_assistant_name,
)
from state_db import EMPTY_TEMPLATES

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PLUGIN_ROOT / "shared" / "config"


_FALLBACK_REGISTERED_SKILLS = [
    "daily-briefing", "deadline-tracker", "note-taker", "todo-list",
    "calendar-manager", "drive-filer", "meeting-prep", "weekly-review",
    "document-preparer", "pipeline-manager", "bookkeeper", "deep-research",
    "entity-research", "travel-itinerary", "backup", "email-organisation", "self-sign",
]
WORKFLOW_SKILL_NAME_MAX = 32


def _overlay_skill_names() -> list[str]:
    """Discover workflow-installed overlay skills: skills.local/*/SKILL.md."""
    root = PLUGIN_ROOT / "skills.local"
    if not root.is_dir():
        return []
    try:
        children = sorted(root.iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    names: list[str] = []
    for child in children:
        if not child.is_dir():
            continue
        name = child.name
        if not name or name.startswith(".") or len(name) > WORKFLOW_SKILL_NAME_MAX:
            continue
        if (child / "SKILL.md").is_file():
            names.append(name)
    return names


def _with_overlay_skills(skills: list[str]) -> list[str]:
    """Append overlay skill names not already present (profile order, then sorted overlays)."""
    merged = list(skills)
    seen = set(merged)
    for name in _overlay_skill_names():
        if name not in seen:
            merged.append(name)
            seen.add(name)
    return merged


def _get_registered_skills() -> list[str]:
    """Read registered skills from plugin.yaml based on active profile, plus skills.local overlays."""
    import os as _os
    plugin_yaml = PLUGIN_ROOT / "plugin.yaml"
    if not plugin_yaml.exists():
        return _with_overlay_skills(list(_FALLBACK_REGISTERED_SKILLS))
    try:
        data = _load_yaml(plugin_yaml) or {}
        # Determine profile: env var > plugin.yaml key > "default"
        profile = _os.getenv("CHIEF_OF_STAFF_SKILL_PROFILE") or data.get("skill_profile") or "default"
        profiles = data.get("skill_profiles", {})
        profile_data = profiles.get(profile, {})
        skills = profile_data.get("registered", [])
        if skills:
            return _with_overlay_skills(_filter_configured_skills(skills))
        # Fallback to default profile
        default_data = profiles.get("default", {})
        return _with_overlay_skills(_filter_configured_skills(default_data.get("registered", [
            *_FALLBACK_REGISTERED_SKILLS,
        ])))
    except Exception:
        return _with_overlay_skills(_filter_configured_skills(list(_FALLBACK_REGISTERED_SKILLS)))


NOTION_SKILLS = frozenset({"notion-sync", "notion-wiki"})


def _filter_configured_skills(skills: list[str]) -> list[str]:
    """Hide externally-backed skills when their required config is absent."""
    if "esign-connector" not in skills and not (NOTION_SKILLS | {"prospecting"}) & set(skills):
        return skills
    config_path = _config_path(os.getenv("CHIEF_OF_STAFF_CONFIG"))
    data, _ = _parse_config(config_path)
    data = data if isinstance(data, dict) else {}
    hidden: set[str] = set()
    esign = data.get("esign") if isinstance(data.get("esign"), dict) else {}
    if not str(esign.get("url") or "").strip():
        hidden.add("esign-connector")
    notion = data.get("notion") if isinstance(data.get("notion"), dict) else {}
    if not (notion.get("databases") or notion.get("wiki_parent_page")):
        hidden |= NOTION_SKILLS
    spend = data.get("spend") if isinstance(data.get("spend"), dict) else {}
    if not any(isinstance(v, dict) for v in spend.values()):
        hidden.add("prospecting")  # paid lead data needs a spend provider and budget
    return [skill for skill in skills if skill not in hidden]


def get_all_skills():
    """Get the list of skills to check (evaluated at call time, not import time)."""
    return _get_registered_skills()


# ALL_SKILLS is evaluated lazily — call get_all_skills() in the check function
ALL_SKILLS = None  # Will be set on first check call
REQUIRED_CONFIG_SECTIONS = ["company", "google", "paths", "delivery"]


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    fix_applied: bool = False


def _load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _copy_example(name: str) -> bool:
    live = CONFIG_DIR / name
    example = CONFIG_DIR / f"{name}.example"
    if not live.exists() and example.exists():
        shutil.copy2(example, live)
        return True
    return False


def _config_path(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    # Multi-company: follow the same selection as load_config. On a registry
    # error, fall back to the default path; _check_company_registry reports it.
    try:
        from config_loader import _registry_config_path

        return _registry_config_path()[0].expanduser().resolve()
    except Exception:
        return CONFIG_DIR / "company.yaml"


def _parse_config(config_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not config_path.exists():
        return None, f"missing: {config_path}"
    try:
        data = _load_yaml(config_path) or {}
        if not isinstance(data, dict):
            return None, "company.yaml top-level value is not a mapping"
        return data, None
    except Exception as exc:
        return None, str(exc)


def _project_root_from_data(data: Mapping[str, Any] | None, config_path: Path) -> Path | None:
    if not data:
        return None
    try:
        raw = data["paths"]["project_root"]
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = config_path.parent / path
        return path.resolve()
    except Exception:
        return None


def _check_plugin_root(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    manifest = PLUGIN_ROOT / "plugin.yaml"
    if not PLUGIN_ROOT.exists():
        return CheckResult("plugin_root", "fail", f"Plugin root missing: {PLUGIN_ROOT}")
    if not manifest.exists():
        return CheckResult("plugin_root", "fail", "plugin.yaml missing")
    try:
        loaded = _load_yaml(manifest)
        if not isinstance(loaded, dict) or loaded.get("name") != "chief-of-staff":
            return CheckResult("plugin_root", "fail", "plugin.yaml invalid or wrong name")
        return CheckResult("plugin_root", "pass", str(PLUGIN_ROOT))
    except Exception as exc:
        return CheckResult("plugin_root", "fail", f"plugin.yaml parse failed: {exc}")


def _check_skills(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    skills = get_all_skills()
    missing: list[str] = []
    invalid: list[str] = []
    for skill in skills:
        path = _effective_skill_path(skill)
        if not path.exists():
            missing.append(skill)
            continue
        try:
            _load_skill_frontmatter(path)
        except Exception as exc:
            invalid.append(f"{skill}: {exc}")
    if missing or invalid:
        detail_parts = []
        if missing:
            detail_parts.append(f"missing: {missing}")
        if invalid:
            detail_parts.append(f"invalid: {invalid}")
        return CheckResult("skills", "fail", "; ".join(detail_parts))
    return CheckResult("skills", "pass", f"all {len(skills)} effective skills present")


def _effective_skill_path(skill: str) -> Path:
    overlay = PLUGIN_ROOT / "skills.local" / skill / "SKILL.md"
    if overlay.exists():
        return overlay
    return PLUGIN_ROOT / "skills" / skill / "SKILL.md"


def _load_skill_frontmatter(path: Path) -> Mapping[str, Any]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError("missing YAML frontmatter")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise ValueError("malformed YAML frontmatter")
    loaded = yaml.safe_load(parts[1])
    if not isinstance(loaded, Mapping):
        raise ValueError("frontmatter is not a mapping")
    return loaded


def _check_company_yaml(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    applied = False
    if not config_path.exists() and fix and config_path == CONFIG_DIR / "company.yaml":
        applied = _copy_example("company.yaml")
        data, _ = _parse_config(config_path)
    if data is None:
        return CheckResult("company_yaml", "fail", f"company.yaml missing or invalid at {config_path}", applied)
    loaded = load_config(str(config_path))
    if loaded is None:
        return CheckResult("company_yaml", "warn", f"{config_path} parses but strict validation reported errors", applied)
    return CheckResult("company_yaml", "pass", str(config_path), applied)


def _check_required_sections(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    missing = [s for s in REQUIRED_CONFIG_SECTIONS if not isinstance((data or {}).get(s), dict)]
    return CheckResult("config_sections", "fail" if missing else "pass", f"missing sections: {missing}" if missing else "required sections present")


def _check_project_root(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    root = _project_root_from_data(data, config_path)
    if root is None:
        return CheckResult("project_root", "fail", "paths.project_root missing or invalid")
    applied = False
    if not root.exists() and fix:
        root.mkdir(parents=True, exist_ok=True)
        applied = True
    return CheckResult("project_root", "pass" if root.exists() else "fail", str(root), applied)


def _check_yaml_stores(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    root = _project_root_from_data(data, config_path)
    if root is None:
        return CheckResult("yaml_stores", "fail", "project root unavailable")
    db_path = root / "state.db"
    missing: list[str] = []
    invalid: list[str] = []
    applied = False
    cfg = data if isinstance(data, dict) else {"paths": {"project_root": str(root)}}
    if "paths" not in cfg:
        cfg = {**cfg, "paths": {"project_root": str(root)}}
    elif not isinstance(cfg.get("paths"), dict) or not cfg["paths"].get("project_root"):
        cfg = {**cfg, "paths": {**(cfg.get("paths") or {}), "project_root": str(root)}}

    def _seed_yaml(store: str, template: dict[str, Any]) -> None:
        ypath = root / f"{store}.yaml"
        if not ypath.exists():
            root.mkdir(parents=True, exist_ok=True)
            ypath.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")

    try:
        from state_db import StateDB
        db = StateDB(cfg)
        try:
            for store, template in EMPTY_TEMPLATES.items():
                loaded = db.get_kv(store)
                ypath = root / f"{store}.yaml"
                if loaded is None:
                    missing.append(store)
                    if fix:
                        db.put_kv(store, dict(template))
                        _seed_yaml(store, dict(template))
                        applied = True
                elif not isinstance(loaded, dict):
                    invalid.append(store)
                elif fix and not ypath.exists():
                    _seed_yaml(store, loaded if loaded else dict(template))
                    applied = True
        finally:
            db.close()
    except Exception as exc:
        if not db_path.exists() and not fix:
            missing = list(EMPTY_TEMPLATES)
            return CheckResult("yaml_stores", "fail", f"state.db missing ({exc})")
        if fix:
            try:
                from state_db import StateDB
                root.mkdir(parents=True, exist_ok=True)
                db = StateDB(cfg)
                for store, template in EMPTY_TEMPLATES.items():
                    if db.get_kv(store) is None:
                        db.put_kv(store, dict(template))
                    _seed_yaml(store, dict(template))
                db.close()
                applied = True
                missing = []
            except Exception as fix_exc:
                return CheckResult("yaml_stores", "fail", f"state.db: {fix_exc}")
        else:
            return CheckResult("yaml_stores", "fail", f"state.db: {exc}")
    status = "pass" if not missing and not invalid else ("warn" if applied and not invalid else "fail")
    return CheckResult(
        "yaml_stores",
        status,
        f"missing={missing} invalid={invalid}" if (missing or invalid) else "state.db kv stores ok",
        applied,
    )


def _check_google_workspace(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    home = get_hermes_home()
    paths = [home / "skills" / "productivity" / "google-workspace" / "SKILL.md", home / "skills" / "google-workspace" / "SKILL.md"]
    ok = any(p.exists() for p in paths)
    return CheckResult("google_workspace_skill", "pass" if ok else "warn", "installed" if ok else "google-workspace skill not found")


def _check_google_auth(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    # Check if active provider is composio — skip Google auth check if so
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    provider = workspace.get("provider", "google_api")
    if provider != "google_api":
        return CheckResult("google_auth", "warn", f"skipped — active provider is {provider}")

    google = (data or {}).get("google") if isinstance((data or {}).get("google"), dict) else {}
    if not google or not google.get("delegate_email"):
        return CheckResult("google_auth", "warn", "skipped: google config incomplete")

    # Google provider: run detailed service-account checks
    details: list[str] = []
    all_pass = True

    # Check google_api.py script exists
    try:
        sys.path.insert(0, str(PLUGIN_ROOT / "shared" / "scripts"))
        from providers.google_workspace import _find_google_api_script
        _find_google_api_script()
        details.append("google_api_script: found")
    except FileNotFoundError:
        details.append("google_api_script: NOT found")
        all_pass = False

    # Check service account file
    sa_path = str(google.get("service_account_path", ""))
    if sa_path:
        sa = Path(sa_path).expanduser()
        if sa.exists():
            details.append("google_service_account_file: found")
        else:
            details.append(f"google_service_account_file: NOT found at {sa}")
            all_pass = False
    else:
        details.append("google_service_account_file: not configured")
        all_pass = False

    # Check account_alias
    account_alias = str(google.get("account_alias", ""))
    if account_alias:
        details.append(f"google_account_alias: {account_alias}")
    else:
        details.append("google_account_alias: NOT set")
        all_pass = False

    # Check delegate_email
    delegate = str(google.get("delegate_email", ""))
    if delegate:
        details.append(f"google_delegate_email: {delegate}")
    else:
        details.append("google_delegate_email: NOT set")
        all_pass = False

    # Health check: calendar list with delegation flags
    if all_pass:
        try:
            from workspace_client import get_workspace_client
            client = get_workspace_client(data or {})
            healthy = client.health_check()
            if healthy:
                details.append(f"google_auth: calendar list succeeded through --account {account_alias} --as {delegate}")
            else:
                details.append("google_auth: health check returned False")
                all_pass = False
        except Exception as exc:
            details.append(f"google_auth: failed — {exc}")
            all_pass = False

    return CheckResult("google_auth", "pass" if all_pass else "warn", "; ".join(details))


def _check_jurisdiction_pack(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    code = str(((data or {}).get("company") or {}).get("jurisdiction", "")).lower() if isinstance((data or {}).get("company"), dict) else ""
    if not code:
        return CheckResult("jurisdiction_pack", "fail", "company.jurisdiction missing")
    path = CONFIG_DIR / "jurisdictions" / f"{code}.yaml"
    return CheckResult("jurisdiction_pack", "pass" if path.exists() else "fail", str(path))


def _check_config_file(name: str) -> Callable[[bool, dict[str, Any] | None, Path], CheckResult]:
    def check(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
        applied = False
        path = CONFIG_DIR / name
        if not path.exists() and fix:
            applied = _copy_example(name)
        if not path.exists():
            return CheckResult(name.replace(".yaml", ""), "fail", f"missing: {path}", applied)
        try:
            _load_yaml(path)
            return CheckResult(name.replace(".yaml", ""), "pass", str(path), applied)
        except Exception as exc:
            return CheckResult(name.replace(".yaml", ""), "fail", str(exc), applied)
    return check


def _check_signature(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    self_sign = (data or {}).get("self_sign") if isinstance((data or {}).get("self_sign"), dict) else None
    if not self_sign or not self_sign.get("signature_image"):
        return CheckResult("signature_image", "warn", "skipped: self-sign not configured")
    raw = Path(str(self_sign["signature_image"])).expanduser()
    path = raw if raw.is_absolute() else PLUGIN_ROOT / raw
    return CheckResult("signature_image", "pass" if path.exists() else "warn", str(path))


def _check_assistant_name(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Warn when assistant.name is unset — named invocation is how operators
    route requests to CoS skills instead of generic email/calendar handlers.

    Examples that rely on a name: \"Ask Ada to check my email\", \"Ada, what's on today?\".
    """
    assistant = (data or {}).get("assistant") if isinstance((data or {}).get("assistant"), dict) else {}
    raw = assistant.get("name") if assistant else None
    name = str(raw).strip() if raw is not None else ""

    if not name:
        return CheckResult(
            "assistant_name",
            "warn",
            "assistant.name not set in company.yaml — named triggers "
            "(\"Ask <name> to check my email\") will not route to CoS skills. "
            "Set assistant.name (e.g. via bootstrap --assistant-name Ada).",
        )

    if not is_default_assistant_name(name):
        try:
            validate_assistant_name(name)
        except ValueError as exc:
            return CheckResult(
                "assistant_name",
                "warn",
                f"{exc}. Until it is fixed, the Hermes slash command is /cos only. "
                "Rename with bootstrap --assistant-name <Name>.",
            )

    if is_default_assistant_name(name):
        return CheckResult(
            "assistant_name",
            "pass",
            f"assistant.name='{name}' (generic default — a distinctive name "
            "improves routing away from Hermes generic email/calendar handlers)",
        )

    return CheckResult("assistant_name", "pass", f"assistant.name='{name}'")


def _check_wiki(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    paths = (data or {}).get("paths") if isinstance((data or {}).get("paths"), dict) else {}
    raw = paths.get("wiki_path") if paths else None
    root = Path(str(raw)).expanduser().resolve() if raw else (_project_root_from_data(data, config_path) / "wiki" if _project_root_from_data(data, config_path) else None)
    if root is None:
        return CheckResult("wiki", "fail", "wiki path unavailable")
    applied = False
    if fix:
        root.mkdir(parents=True, exist_ok=True)
        for filename, text in {"purpose.md": "# Purpose\n\nDescribe the company operating context.\n", "SCHEMA.md": "# Wiki Schema\n\nDocument naming and linking conventions.\n"}.items():
            p = root / filename
            if not p.exists():
                p.write_text(text, encoding="utf-8")
                applied = True
    missing = [f for f in ("purpose.md", "SCHEMA.md") if not (root / f).exists()]
    return CheckResult("wiki", "pass" if not missing else "fail", f"{root}; missing={missing}" if missing else str(root), applied)


def _check_docuseal(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    esign = (data or {}).get("esign") if isinstance((data or {}).get("esign"), dict) else {}
    if not esign or str(esign.get("provider", "")).lower() != "docuseal":
        return CheckResult("docuseal", "warn", "skipped: e-sign not configured for DocuSeal")
    url = str(esign.get("url") or "").rstrip("/")
    api_key = plugin_secrets.get("DOCUSEAL_API_KEY", "")
    mcp_token = plugin_secrets.get("DOCUSEAL_MCP_TOKEN", "")
    auth_mode = str(esign.get("auth_mode", "auto")).lower()
    if not url or not (api_key or mcp_token):
        return CheckResult("docuseal", "warn", "skipped: missing DocuSeal URL or DOCUSEAL_API_KEY/DOCUSEAL_MCP_TOKEN")
    unsafe_reason, pinned_dns = _validated_docuseal_url_resolution(url, esign)
    if unsafe_reason:
        return CheckResult("docuseal", "fail", unsafe_reason)
    opener = _docuseal_opener()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "chief-of-staff-doctor/1.0"})
        with _docuseal_pinned_dns(pinned_dns), opener.open(req, timeout=10) as resp:  # nosec - configured URL health check
            ok = resp.status < 500
        detail = f"HTTP {resp.status}"
        api_key_required = auth_mode in ("auto", "mcp_and_api", "pro_api_only")
        api_key_verified = False
        # Check credential completeness based on auth_mode.
        missing_creds = []
        if auth_mode in ("auto", "mcp_and_api"):
            if not mcp_token:
                missing_creds.append("DOCUSEAL_MCP_TOKEN (needed for template creation)")
            if not api_key:
                missing_creds.append("DOCUSEAL_API_KEY (needed for field placement + submissions)")
        elif auth_mode == "pro_api_only":
            if not api_key:
                missing_creds.append("DOCUSEAL_API_KEY (required for pro_api_only mode)")
        if missing_creds:
            detail += ", missing: " + "; ".join(missing_creds)
            return CheckResult("docuseal", "fail", detail)
        # If API key is available, verify it works against REST /api/templates.
        if api_key:
            try:
                api_req = urllib.request.Request(
                    f"{url}/api/templates?limit=1",
                    headers={"X-Auth-Token": api_key, "User-Agent": "chief-of-staff-doctor/1.0"},
                )
                with _docuseal_pinned_dns(pinned_dns), opener.open(api_req, timeout=10) as api_resp:  # nosec - configured URL health check
                    api_key_verified = api_resp.status < 400
                if not api_key_verified:
                    return CheckResult("docuseal", "warn", f"{detail}, API key check failed (HTTP {api_resp.status})")
                else:
                    detail += ", API key OK"
            except urllib.error.HTTPError as api_exc:
                if api_exc.code in (401, 403):
                    return CheckResult("docuseal", "fail", f"HTTP {resp.status}, API key invalid (HTTP {api_exc.code})")
                return CheckResult("docuseal", "warn", f"{detail}, API key check failed (HTTP {api_exc.code})")
            except Exception as api_exc:
                return CheckResult("docuseal", "warn", f"{detail}, API key check failed: {api_exc}")
        else:
            detail += ", no API key (PATCH fields unavailable)"
        if api_key_required and not api_key_verified:
            return CheckResult("docuseal", "warn", f"{detail}, API key not verified")
        return CheckResult("docuseal", "pass" if ok else "warn", detail)
    except urllib.error.HTTPError as exc:
        return CheckResult("docuseal", "warn", f"DocuSeal HTTP {exc.code}: {exc.reason}")
    except Exception as exc:
        return CheckResult("docuseal", "warn", f"DocuSeal ping failed: {exc}")


class _NoDocuSealRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _docuseal_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoDocuSealRedirectHandler)


def _unsafe_docuseal_url_reason(url: str, esign: Mapping[str, Any]) -> str | None:
    reason, _pinned_dns = _validated_docuseal_url_resolution(url, esign)
    return reason


def _validated_docuseal_url_resolution(url: str, esign: Mapping[str, Any]) -> tuple[str | None, tuple[str, int, tuple[Any, ...]] | None]:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        return "refusing DocuSeal probe: esign.url must use https", None
    if not parsed.hostname:
        return "refusing DocuSeal probe: esign.url host is missing", None

    host = parsed.hostname.strip().lower().rstrip(".")
    domain = _normalise_docuseal_domain(str(esign.get("domain") or ""))
    if domain and host != domain:
        return "refusing DocuSeal probe: esign.url host must match esign.domain", None

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address and _is_blocked_docuseal_address(address):
        return "refusing DocuSeal probe: esign.url points to link-local or metadata address", None
    if address is None:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            return f"refusing DocuSeal probe: could not resolve esign.url host: {exc}", None
        resolved = [ipaddress.ip_address(info[4][0]) for info in infos]
        if any(_is_blocked_docuseal_address(addr) for addr in resolved):
            return "refusing DocuSeal probe: esign.url host resolves to link-local or metadata address", None
        if infos:
            return None, (host, parsed.port or 443, infos[0])
        return "refusing DocuSeal probe: could not resolve esign.url host", None
    return None, None


@contextlib.contextmanager
def _docuseal_pinned_dns(pinned_dns: tuple[str, int, tuple[Any, ...]] | None) -> Iterator[None]:
    if pinned_dns is None:
        yield
        return

    pinned_host, pinned_port, pinned_info = pinned_dns
    original_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):  # noqa: A002 - socket API name
        normalised_host = str(host).strip().lower().rstrip(".")
        if normalised_host == pinned_host and int(port) == pinned_port:
            sockaddr = pinned_info[4]
            pinned_sockaddr = (sockaddr[0], port, *sockaddr[2:])
            return [(pinned_info[0], pinned_info[1], pinned_info[2], pinned_info[3], pinned_sockaddr)]
        return original_getaddrinfo(host, port, family, type, proto, flags)

    socket.getaddrinfo = getaddrinfo
    try:
        yield
    finally:
        socket.getaddrinfo = original_getaddrinfo


def _is_blocked_docuseal_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Block metadata, link-local, loopback, and private/reserved ranges."""
    metadata_v4 = ipaddress.ip_address("169.254.169.254")
    metadata_v6 = ipaddress.ip_address("fd00:ec2::254")
    if address in {metadata_v4, metadata_v6}:
        return True
    if address.is_link_local:
        return True
    if address.is_loopback:
        return True
    if address.is_private:
        return True
    return False


def _normalise_docuseal_domain(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    parsed = urlparse(value if "://" in value else f"//{value}")
    return (parsed.hostname or value).strip().lower().rstrip(".")


def _check_cron(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        # The cron CLI resolves its jobs store via get_hermes_home(); pass the
        # same resolution we use everywhere else, or a nonstandard-HERMES_HOME
        # install (e.g. HERMES_HOME=~/hermes while ~/.hermes also exists)
        # probes the wrong store and reports phantom missing references.
        env = dict(os.environ)
        home = str(get_hermes_home())
        env.pop("CHIEF_OF_STAFF_HERMES_HOME", None)
        env["HERMES_HOME"] = home
        proc = subprocess.run(
            ["hermes", "cron", "list", "--all"], capture_output=True, text=True, timeout=15, check=False, env=env
        )
    except Exception as exc:
        return CheckResult("cron_jobs", "warn", f"cannot inspect cron jobs: {exc}")
    out = proc.stdout + proc.stderr
    missing = [name for name in ("daily-briefing", "deadline-tracker") if name not in out]
    return CheckResult("cron_jobs", "pass" if not missing else "warn", f"missing references: {missing}" if missing else "daily briefing and deadline tracker configured")


def _check_compile(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    failures: list[str] = []
    for path in list((PLUGIN_ROOT / "shared" / "scripts").glob("*.py")) + list((PLUGIN_ROOT / "skills").glob("*/scripts/*.py")) + [PLUGIN_ROOT / "__init__.py", PLUGIN_ROOT / "hooks.py"]:
        if path.exists():
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                failures.append(f"{path.relative_to(PLUGIN_ROOT)}: {exc.msg}")
    return CheckResult("python_compile", "pass" if not failures else "fail", "all scripts compile" if not failures else "; ".join(failures[:5]))


# (import name, distribution name) for every package in requirements.txt.
# pymupdf is imported under its modern name — importing the legacy `fitz` alias
# prints a deprecation warning straight to stdout, which corrupts --json output.
REQUIRED_PACKAGES: tuple[tuple[str, str], ...] = (
    ("yaml", "PyYAML"),
    ("docx", "python-docx"),
    ("pymupdf", "pymupdf"),
    ("requests", "requests"),
    ("google.auth", "google-auth"),
    ("cryptography", "cryptography"),
    ("msal", "msal"),
)


def _check_packages(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Import every declared dependency, rather than only looking for it.

    ``importlib.util.find_spec`` reports an installed-but-broken package as
    present. The common real-world case is a distro-managed ``cryptography``
    whose ``_cffi_backend`` is missing: the spec resolves, and then importing
    it raises ``pyo3_runtime.PanicException`` — which is a ``BaseException``,
    not an ``Exception``, so a naive ``except Exception`` would let it escape
    as an unreadable Rust backtrace. Catch broadly and report a sentence.

    Imports run with stdout redirected: a package that chatters on import
    (PyMuPDF's legacy alias does) would otherwise corrupt ``doctor --json``.
    """
    broken: list[str] = []
    for module, label in REQUIRED_PACKAGES:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                importlib.import_module(module)
        except BaseException as exc:  # noqa: BLE001 - pyo3 panics are BaseExceptions
            broken.append(f"{label} ({type(exc).__name__}: {exc})")

    if not broken:
        return CheckResult(
            "python_packages", "pass",
            f"all {len(REQUIRED_PACKAGES)} declared dependencies import cleanly",
        )
    return CheckResult(
        "python_packages", "fail",
        "not importable: " + "; ".join(broken)
        + " — reinstall with: pip install --force-reinstall -r requirements.txt "
          "(a distro-managed package may be shadowing the pip one)",
    )


def _check_audit_runs(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    root = _project_root_from_data(data, config_path)
    if root is None:
        return CheckResult("audit_runs_dirs", "fail", "project root unavailable")
    applied = False
    for d in (root / ".audit", root / ".runs"):
        if not d.exists() and fix:
            d.mkdir(parents=True, exist_ok=True)
            applied = True
    missing = [str(d) for d in (root / ".audit", root / ".runs") if not d.exists()]
    return CheckResult("audit_runs_dirs", "pass" if not missing else "warn", "present" if not missing else f"missing: {missing}", applied)


def _parse_briefing_merge_log_line(
    line: str,
) -> tuple[Any, str, str, str, str] | None:
    """Parse one merge-log line.

    Returns ``(ts, ts_raw, artifact, status, reason)`` or ``None`` when the
    line is unreadable (bad JSON, or no usable ``ts``). Blank lines are not
    passed here. ``reason`` is the audit field of that name; the writer omits
    it, so a missing value is an empty string.
    """
    from datetime import datetime, timezone

    try:
        item = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(item, dict) or "ts" not in item:
        return None
    ts_raw = item.get("ts")
    if not isinstance(ts_raw, str) or not ts_raw.strip():
        return None
    try:
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    artifact = item.get("artifact")
    status = item.get("status")
    reason = item.get("reason")
    if not isinstance(artifact, str):
        artifact = ""
    if not isinstance(status, str):
        status = ""
    if reason is None:
        reason = ""
    elif not isinstance(reason, str):
        reason = str(reason)
    return ts, ts_raw, artifact, status, reason


def _check_briefing_archive(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Report when the briefing archive was last merged, and warn after 36h.

    Staleness follows successful briefing merges only (``merged`` / ``noop``).
    A newer ``refused`` or ``error`` is surfaced as the last attempt. Malformed
    log lines are skipped and counted; the check warns unavailable only when
    the log file is non-empty and no line is readable.
    """
    try:
        from datetime import datetime, timedelta, timezone

        from briefing_attribution import LOG_NAME

        root = _project_root_from_data(data, config_path)
        if root is None:
            raise RuntimeError("config missing")
        archive_exists = (root / "briefing.md").is_file()
        log_path = root / LOG_NAME
        successes: list[tuple[Any, str]] = []
        failures: list[tuple[Any, str, str, str]] = []
        overall: list[tuple[Any, str, str, str]] = []
        readable = 0
        unreadable = 0
        if log_path.is_file():
            for line in log_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                parsed = _parse_briefing_merge_log_line(line)
                if parsed is None:
                    unreadable += 1
                    continue
                readable += 1
                ts, ts_raw, artifact, status, reason = parsed
                if artifact != "briefing":
                    continue
                overall.append((ts, ts_raw, status, reason))
                if status in ("merged", "noop"):
                    successes.append((ts, ts_raw))
                elif status in ("refused", "error"):
                    failures.append((ts, ts_raw, status, reason))

        def detail(base: str, last_attempt: str | None = None) -> str:
            parts = [base]
            if last_attempt:
                parts.append(last_attempt)
            if unreadable:
                parts.append(f"{unreadable} unreadable log line" + ("s" if unreadable != 1 else ""))
            return "; ".join(parts)

        if readable == 0 and unreadable > 0:
            return CheckResult(
                "briefing_archive",
                "warn",
                f"briefing archive unavailable: {unreadable} unreadable log line" + ("s" if unreadable != 1 else ""),
            )
        if successes:
            ts, ts_raw = max(successes, key=lambda pair: pair[0])
            stale = archive_exists and datetime.now(timezone.utc) - ts > timedelta(hours=36)
            base = f"briefing archive last merged: {ts_raw}"
            if stale:
                base += " (>36h ago)"
            last_attempt = None
            newest = max(overall, key=lambda item: item[0])
            if newest[2] in ("refused", "error") and newest[0] > ts:
                last_attempt = f"last attempt: {newest[1]} {newest[2]}" + (f": {newest[3]}" if newest[3] else "")
            return CheckResult(
                "briefing_archive",
                "warn" if stale else "pass",
                detail(base, last_attempt),
            )
        if failures and archive_exists:
            ts, ts_raw, status, reason = max(failures, key=lambda item: item[0])
            return CheckResult(
                "briefing_archive",
                "warn",
                detail(
                    "briefing archive not successfully merged "
                    f"(last attempt: {ts_raw} {status}" + (f": {reason}" if reason else "") + ")"
                ),
            )
        if archive_exists:
            return CheckResult(
                "briefing_archive",
                "warn",
                detail(
                    "briefing archive not merged in the last 36h (or ever) — attribution helper unused"
                ),
            )
        return CheckResult(
            "briefing_archive",
            "pass",
            detail("no briefing archive yet (attribution helper idle)"),
        )
    except Exception as exc:
        return CheckResult("briefing_archive", "warn", f"briefing archive unavailable: {exc}")


def _check_workspace_provider(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check which workspace provider is configured and report capabilities."""
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    provider = workspace.get("provider", "google_api")
    mode = workspace.get("mode", "direct")

    # Report capabilities — mode-aware for composio
    try:
        sys.path.insert(0, str(PLUGIN_ROOT / "shared" / "scripts"))
        from workspace_capabilities import get_capabilities, unsupported_actions
        cap_provider = _capability_provider_for_workspace(workspace)
        caps = get_capabilities(cap_provider)
        # Fallback to bare provider if mode-specific caps not found
        if not caps:
            caps = get_capabilities(provider)
        supported = [k for k, v in caps.items() if v]
        unsupported = unsupported_actions(cap_provider) or unsupported_actions(provider)
        detail = f"{provider} {mode} ({cap_provider}) — supported: {', '.join(supported)}"
        if unsupported:
            detail += f"; unsupported: {', '.join(unsupported)}"
    except Exception:
        detail = f"{provider} {mode}"
    return CheckResult("workspace_provider", "pass", detail)


def _capability_provider_for_workspace(workspace: Mapping[str, Any]) -> str:
    provider = str(workspace.get("provider", "google_api") or "google_api")
    # MCP is the only Composio mode (SDK/direct was removed); a missing mode means mcp.
    mode = str(workspace.get("mode", "mcp") or "mcp")
    if provider != "composio":
        return provider
    try:
        from composio_family import _resolve_composio_family
        family = _resolve_composio_family(workspace, warn=False)
    except Exception:
        family = "google"
    if family == "microsoft":
        return f"composio_microsoft:{mode}"
    return f"composio:{mode}"


def _check_composio(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check Composio configuration — MCP mode only."""
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    provider = workspace.get("provider", "google_api")

    if provider != "composio":
        return CheckResult("composio", "pass", "skipped: provider is not composio")

    mode = workspace.get("mode", "mcp")

    if mode == "sdk":
        return CheckResult("composio", "fail",
                           "SDK mode removed in v0.1.9 — change to mode: mcp and set COMPOSIO_MCP_KEY")

    details: list[str] = [f"mode: {mode}"]
    all_pass = True

    # MCP mode: check COMPOSIO_MCP_KEY
    mcp_cfg = workspace.get("mcp", {})
    key_env = mcp_cfg.get("key_env", "COMPOSIO_MCP_KEY")
    if plugin_secrets.get(key_env):
        details.append(f"{key_env}: set")
    else:
        details.append(f"{key_env}: NOT set")
        all_pass = False

    endpoint = mcp_cfg.get("endpoint", "https://connect.composio.dev/mcp")
    details.append(f"endpoint: {endpoint}")

    # Check MCP initialize
    try:
        sys.path.insert(0, str(PLUGIN_ROOT / "shared" / "scripts"))
        from mcp_client import MCPClient
        client = MCPClient(endpoint=endpoint, key_env=key_env)
        client.initialize()
        details.append("mcp_initialize: pass")
        meta_tools = [t.get("name", "?") for t in client.list_tools()]
        details.append(f"meta_tools: {', '.join(meta_tools)}")
    except Exception as exc:
        details.append(f"mcp_initialize: failed — {exc}")
        all_pass = False

    # Check connections via metadata. The toolkit set is family-aware so a
    # Composio Microsoft connection reports outlook/one_drive, not the Google
    # toolkits (family: explicit config wins, else inferred from the toolkit list).
    family = workspace.get("family")
    toolkits_cfg = workspace.get("toolkits", [])
    if str(family or "").strip().lower() == "microsoft" or (
        isinstance(toolkits_cfg, list)
        and any(str(t).strip().lower() in ("outlook", "one_drive", "onedrive") for t in toolkits_cfg)
    ):
        expected_toolkits = ("outlook", "one_drive")
        connect_hint_tk = "outlook"
    else:
        expected_toolkits = ("gmail", "googlecalendar", "googledrive")
        connect_hint_tk = "gmail"
    try:
        from providers.composio_mcp_workspace import load_session_meta
        meta = load_session_meta(data or {})
        if meta and meta.get("connections"):
            for tk in expected_toolkits:
                status = meta.get("connections", {}).get(tk, {}).get("status", "unknown")
                if status == "connected":
                    details.append(f"{tk}: connected")
                else:
                    details.append(f"{tk}: {status}")
        else:
            details.append(
                f"no session metadata — run: connect_workspace.py "
                f"--provider composio --connect {connect_hint_tk}"
            )
    except Exception as exc:
        details.append(f"connection check failed: {exc}")

    return CheckResult("composio", "pass" if all_pass else "warn", "; ".join(details))


def _check_m365(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check Microsoft 365 (Graph) configuration when provider is m365."""
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    provider = workspace.get("provider", "google_api")

    if provider != "m365":
        return CheckResult("m365", "pass", "skipped: provider is not m365")

    m365 = (data or {}).get("m365", {}) if isinstance((data or {}).get("m365"), dict) else {}
    auth_mode = str(m365.get("auth", "client_credentials") or "client_credentials")
    details: list[str] = [f"auth: {auth_mode}"]
    all_pass = True

    # Required config fields
    for field in ("tenant_id", "client_id"):
        if m365.get(field):
            details.append(f"{field}: set")
        else:
            details.append(f"{field}: NOT set")
            all_pass = False

    if auth_mode == "client_credentials":
        if m365.get("user_principal"):
            details.append(f"user_principal: {m365.get('user_principal')}")
        else:
            details.append("user_principal: NOT set (required for client_credentials)")
            all_pass = False
        secret_env = str(m365.get("client_secret_env", "M365_CLIENT_SECRET") or "M365_CLIENT_SECRET")
        if os.getenv(secret_env):
            details.append(f"{secret_env}: set")
        else:
            details.append(f"{secret_env}: NOT set")
            all_pass = False
    else:
        details.append("device_code: interactive sign-in (no client secret needed)")

    # msal importable?
    if importlib.util.find_spec("msal") is not None:
        details.append("msal: importable")
    else:
        details.append("msal: NOT installed (pip install msal)")
        all_pass = False

    # Optional live token + health check — must not blow up offline.
    if all_pass:
        try:
            sys.path.insert(0, str(PLUGIN_ROOT / "shared" / "scripts"))
            from workspace_client import get_workspace_client
            client = get_workspace_client(data or {})
            healthy = client.health_check()
            details.append(f"health_check: {'pass' if healthy else 'failed'}")
            if not healthy:
                all_pass = False
        except Exception as exc:
            details.append(f"health_check: skipped — {exc}")

    return CheckResult("m365", "pass" if all_pass else "warn", "; ".join(details))


def _check_google_mcp(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check the google_mcp provider's config (no network: doctor stays offline)."""
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    provider = workspace.get("provider", "google_api")
    if provider != "google_mcp":
        return CheckResult("google_mcp", "pass", "skipped: provider is not google_mcp")

    google = (data or {}).get("google") if isinstance((data or {}).get("google"), dict) else {}
    details: list[str] = []
    all_pass = True
    delegate = str((google or {}).get("delegate_email") or "").strip()
    if delegate:
        details.append(f"delegate_email: {delegate}")
    else:
        details.append("delegate_email: NOT set")
        all_pass = False
    try:
        from providers.google_contacts import service_account_settings
        sa_source, _ = service_account_settings(data or {})
    except Exception as exc:  # pragma: no cover - import failure is reported, not raised
        sa_source = ""
        details.append(f"key source: unavailable ({exc})")
    if sa_source == plugin_secrets.SA_SECRET_SOURCE:
        details.append(f"key: {plugin_secrets.SA_JSON_ENV} secret")
    elif sa_source:
        if plugin_secrets.under_hermes():
            details.append(f"key: a file under Hermes — use the {plugin_secrets.SA_JSON_ENV} secret")
            all_pass = False
        elif Path(sa_source).expanduser().is_file():
            details.append("key: service_account_path found")
        else:
            details.append(f"key: service_account_path NOT found at {Path(sa_source).expanduser()}")
            all_pass = False
    else:
        details.append("key: no google.service_account_path or GOOGLE_SERVICE_ACCOUNT_JSON secret")
        all_pass = False
    for module in ("requests", "google.oauth2"):
        try:
            found = importlib.util.find_spec(module) is not None
        except ModuleNotFoundError:
            found = False
        if not found:
            details.append(f"{module}: NOT installed")
            all_pass = False
    details.append("scopes: gmail.modify, calendar (or calendar.events), drive — domain-wide delegation must allow the minted set")
    if _hosted_refusal("google_mcp"):
        details.append("hosted cloud session: refused (holds a service-account key)")
        all_pass = False
    return CheckResult("google_mcp", "pass" if all_pass else "warn", "; ".join(details))


def _check_google_rest_deprecation(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Warn (never fail) when Google is reached through its REST APIs (Workspace AI Tools Addendum)."""
    integrations = (data or {}).get("integrations", {}) if isinstance((data or {}).get("integrations"), dict) else {}
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    try:
        from capability_report import google_rest_deprecation

        warning = google_rest_deprecation(workspace)
    except Exception:  # pragma: no cover - the report module ships alongside
        warning = ""
    if warning:
        return CheckResult("google_rest_deprecation", "warn", warning)
    return CheckResult("google_rest_deprecation", "pass", "skipped: Google is not reached through its REST APIs")


def _hosted_refusal(provider: str) -> str | None:
    try:
        from workspace_guardrails import hosted_session_refusal
    except Exception:  # pragma: no cover
        return None
    return hosted_session_refusal(provider)


def _check_webhook_config(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check webhook security configuration."""
    try:
        from webhook_validation import validate_secret_config
        result = validate_secret_config()
        endpoints = result.get("endpoints", {})
        issues = result.get("issues", [])
        enabled = [ep for ep, st in endpoints.items() if st != "disabled"]
        if not enabled:
            return CheckResult("webhook_config", "warn",
                "No webhook endpoints enabled. Set CHIEF_OF_STAFF_WEBHOOK_SECRET and/or "
                "CHIEF_OF_STAFF_PUBSUB_AUDIENCE + CHIEF_OF_STAFF_PUBSUB_SERVICE_ACCOUNT + "
                "CHIEF_OF_STAFF_WEBHOOK_CHANNEL_TOKEN. " + "; ".join(issues))
        details = [f"{ep}: {st}" for ep, st in endpoints.items()]
        if issues:
            details.extend(issues)
        return CheckResult("webhook_config", "pass" if not issues else "warn",
            "; ".join(details))
    except Exception as exc:
        return CheckResult("webhook_config", "warn", f"check failed: {exc}")


def _check_state_files(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check that state files exist and are valid JSON."""
    root = _project_root_from_data(data, config_path)
    if not root:
        return CheckResult("state_files", "warn", "project root unknown")
    state_files = [
        "state.db",
        ".email_organisation_policy.json",
        ".email_organisation_classifications.json",
        ".email_organisation_suggestions.json",
    ]
    state_dirs = [".audit", ".runs"]
    details = []
    all_pass = True
    for name in state_files:
        p = root / name
        if not p.exists():
            continue  # optional file
        if name == "state.db":
            try:
                import sqlite3
                conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
                try:
                    conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
                finally:
                    conn.close()
                details.append(f"{name}: ok")
            except Exception as exc:
                details.append(f"{name}: UNREADABLE ({exc})")
                all_pass = False
            continue
        try:
            json.loads(p.read_text())
            details.append(f"{name}: ok")
        except json.JSONDecodeError as exc:
            details.append(f"{name}: MALFORMED ({exc})")
            all_pass = False
    for name in state_dirs:
        p = root / name
        if p.exists():
            details.append(f"{name}/: ok")
        else:
            if fix:
                p.mkdir(parents=True, exist_ok=True)
                details.append(f"{name}/: created")
            else:
                details.append(f"{name}/: missing")
                all_pass = False
    return CheckResult("state_files", "pass" if all_pass else "warn",
        "; ".join(details) if details else "no state files yet")


ORPHANED_EXECUTING_MINUTES = 15  # Only reset executing actions older than this


def _check_orphaned_executing(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check for orphaned 'executing' actions stuck in state.db.

    Only resets actions older than ORPHANED_EXECUTING_MINUTES to avoid
    resetting a genuinely executing action (duplicate-execution risk).
    Actions with missing/invalid executing_at are reported but NOT auto-reset.
    """
    root = _project_root_from_data(data, config_path)
    if not root:
        return CheckResult("orphaned_executing", "warn", "project root unknown")
    db_path = root / "state.db"
    if not db_path.exists() and not (root / ".pending_actions.json").exists():
        return CheckResult("orphaned_executing", "pass", "no pending actions store")
    cfg = data if isinstance(data, dict) else {"paths": {"project_root": str(root)}}
    if not isinstance(cfg.get("paths"), dict) or not cfg.get("paths", {}).get("project_root"):
        cfg = {**cfg, "paths": {**(cfg.get("paths") or {}), "project_root": str(root)}}
    try:
        from state_db import StateDB, revert_stuck_action
        db = StateDB(cfg)
        try:
            executing = [
                a for a in db.list_actions(state="executing")
            ]
        finally:
            db.close()
    except Exception:
        return CheckResult("orphaned_executing", "pass", "pending actions unreadable (checked elsewhere)")
    if not executing:
        return CheckResult("orphaned_executing", "pass", "no orphaned executing actions")

    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    threshold = now - timedelta(minutes=ORPHANED_EXECUTING_MINUTES)

    stale = []
    fresh = []
    no_ts = []

    for a in executing:
        ts_str = a.get("executing_at")
        if not ts_str:
            no_ts.append(a)
            continue
        try:
            ts = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            no_ts.append(a)
            continue
        if ts < threshold:
            stale.append(a)
        else:
            fresh.append(a)

    stale_ids = [str(a.get("id", "?")) for a in stale]
    fresh_ids = [str(a.get("id", "?")) for a in fresh]
    no_ts_ids = [str(a.get("id", "?")) for a in no_ts]

    parts = []
    if stale_ids:
        parts.append(f"{len(stale_ids)} stale (>{ORPHANED_EXECUTING_MINUTES}min): {', '.join(stale_ids)}")
    if fresh_ids:
        parts.append(f"{len(fresh_ids)} fresh (still running): {', '.join(fresh_ids)}")
    if no_ts_ids:
        parts.append(f"{len(no_ts_ids)} missing executing_at: {', '.join(no_ts_ids)}")

    if fix and stale_ids:
        for a in stale:
            revert_stuck_action(cfg, a["id"], max_minutes=ORPHANED_EXECUTING_MINUTES)
        detail = (f"Marked {len(stale_ids)} stale action(s) 'failed' for manual reconciliation "
                  f"(they may already have run): {', '.join(stale_ids)}")
        if fresh_ids:
            detail += f"; {len(fresh_ids)} fresh skipped"
        if no_ts_ids:
            detail += f"; {len(no_ts_ids)} missing executing_at (not reset)"
        return CheckResult("orphaned_executing", "pass" if not fresh_ids else "warn",
            detail, fix_applied=True)
    elif fix and not stale_ids:
        detail = "; ".join(parts) if parts else "no executing actions"
        return CheckResult("orphaned_executing", "warn" if fresh_ids or no_ts_ids else "pass", detail)

    return CheckResult("orphaned_executing", "warn",
        "; ".join(parts) + (f" — run with --fix to reset stale (>{ORPHANED_EXECUTING_MINUTES}min) actions" if stale_ids else ""))


def _check_capability_report(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Report provider capabilities for the configured workspace provider."""
    if not data:
        return CheckResult("capabilities", "warn", "config not loaded")
    integrations = data.get("integrations", {})
    workspace = integrations.get("workspace", {}) if isinstance(integrations, dict) else {}
    try:
        from workspace_capabilities import unsupported_actions, all_actions
        cap_provider = _capability_provider_for_workspace(workspace)
        unsupported = unsupported_actions(cap_provider)
        total = len(all_actions())
        supported = total - len(unsupported)
        details = [f"provider: {cap_provider}", f"capabilities: {supported}/{total} supported"]
        if unsupported:
            details.append(f"unsupported: {', '.join(unsupported[:5])}{'…' if len(unsupported) > 5 else ''}")
        return CheckResult("capabilities", "pass", "; ".join(details))
    except Exception as exc:
        return CheckResult("capabilities", "warn", f"check failed: {exc}")


def _check_smoke_test(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Check if a smoke-test checklist exists and is recent."""
    checklist = PLUGIN_ROOT / "docs" / "SMOKE_TEST_CHECKLIST.md"
    if checklist.exists():
        return CheckResult("smoke_test", "pass", f"checklist at {checklist.relative_to(PLUGIN_ROOT)}")
    return CheckResult("smoke_test", "warn", "no smoke-test checklist found")


def _check_google_contacts(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Can this install perform contacts writes, and by which path?"""
    workspace = ((data or {}).get("integrations") or {}).get("workspace") or {}
    provider = str(workspace.get("provider") or "google_api") if isinstance(workspace, dict) else "google_api"
    if provider != "google_api":
        return CheckResult("google_contacts", "pass", f"not applicable (provider {provider})")
    try:
        from providers.google_contacts import unavailable_summary, write_backends
        backends = write_backends(data or {})
        gap = unavailable_summary(data or {})
    except Exception as exc:
        return CheckResult("google_contacts", "warn", f"cannot check contacts writes: {exc}")
    if gap:
        return CheckResult("google_contacts", "warn", gap)
    paths = sorted({backend for backend, _ in backends.values()})
    via = {"rest": "the People API (service account)", "cli": "google_api.py contacts subcommands"}
    return CheckResult("google_contacts", "pass",
                       "contacts writes via " + " and ".join(via[p] for p in paths))


def _check_cron_prompts(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        from cron_prompts import check_cron_prompts
    except Exception as exc:
        return CheckResult("cron_prompts", "warn", f"cron prompt check unavailable: {exc}")
    return check_cron_prompts(fix, data, config_path)


def _check_cron_skill_files(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        from workflow_cron import check_cron_skill_files

        return check_cron_skill_files(fix, data, config_path)
    except Exception as exc:
        return CheckResult("cron_skill_files", "warn", f"workflow cron checks unavailable: {exc}")


def _check_stale_run(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        from workflow_cron import check_stale_run

        return check_stale_run(fix, data, config_path)
    except Exception as exc:
        return CheckResult("stale_run", "warn", f"workflow cron checks unavailable: {exc}")


def _check_unhonored_advancement(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        from workflow_cron import check_unhonored_advancement

        return check_unhonored_advancement(fix, data, config_path)
    except Exception as exc:
        return CheckResult("unhonored_advancement", "warn", f"workflow cron checks unavailable: {exc}")


def _check_workflow_crons_doc(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    try:
        from workflow_cron import check_workflow_crons_doc

        return check_workflow_crons_doc(fix, data, config_path)
    except Exception as exc:
        return CheckResult("workflow_crons_doc", "warn", f"workflow cron checks unavailable: {exc}")


def _check_break_glass(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Warn while an approval-gate break-glass switch is on in this environment."""
    from workspace_guardrails import break_glass_state
    on = [name for name, value in break_glass_state().items() if value]
    if on:
        return CheckResult("break_glass", "warn",
                           f"approval gates bypassed by {', '.join(on)} — unset unless you set it deliberately")
    return CheckResult("break_glass", "pass", "approval-gate break-glass switches are off")


DENY_RULES_HINT = ("approvals.deny: ['*review_queue.py*approve*', '*review_queue.py*dismiss*', "
                   "'*send_email.py*approve*', '*delete_actions.py*approve*', '*webhook_events.py*approve*']")


def _check_approval_signing(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Signed approvals (approval_signing): enforced once the Hermes gateway enrols the store."""
    try:
        from approval_signing import STORE, signing_state
        from plugin_secrets import under_hermes
        from state_db import _open_db

        config = load_config(config_path, quiet=True)
        if config is None:
            return CheckResult("approval_signing", "pass", "not checked: no config")
        with _open_db(config) as db:
            is_enforced, keys = signing_state(db.get_kv(STORE))
    except Exception as exc:
        return CheckResult("approval_signing", "pass", f"not checked: {exc}")
    if is_enforced:
        return CheckResult(
            "approval_signing", "pass",
            f"signed approvals enforced ({len(keys)} gateway key(s)): only /<name> or /cos in a Hermes "
            f"session can approve or dismiss. Belt and braces: add to Hermes config.yaml {DENY_RULES_HINT}",
        )
    if under_hermes():
        return CheckResult(
            "approval_signing", "warn",
            "running under Hermes but this store is not enrolled for signed approvals: load the plugin in "
            "the Hermes gateway (it enrols on load) and approve with /cos approve <id>",
        )
    return CheckResult(
        "approval_signing", "pass",
        "not enrolled: standalone install, approvals are made by the operator at their own terminal",
    )


def _check_company_registry(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Multi-company registry is valid and a scope is selected (docs/MULTI_COMPANY.md)."""
    try:
        from company_registry import load_registry
        from config_loader import _registry_config_path

        registry = load_registry()
        if registry is None:
            return CheckResult("company_registry", "pass", "no registry — single-company mode")
        _registry_config_path()
    except Exception as exc:
        return CheckResult("company_registry", "fail", str(exc))
    return CheckResult(
        "company_registry", "pass",
        f"{len(registry.companies)} companies, {len(registry.groups)} groups; active config {config_path}",
    )


def _check_executor_accounts(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Executed actions performed from an account other than the declared one."""
    root = _project_root_from_data(data, config_path)
    db_path = root / "state.db" if root else None
    if not db_path or not db_path.exists():
        return CheckResult("executor_accounts", "pass", "no executed actions to check")
    import sqlite3

    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT id, result FROM pending_actions WHERE state='executed' AND result IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return CheckResult("executor_accounts", "warn", f"could not read state.db: {exc}")
    mismatched, unverified = [], []
    for action_id, raw in rows:
        try:
            check = (json.loads(raw) or {}).get("account_check")
        except (ValueError, TypeError, AttributeError):
            continue
        if check == "mismatch":
            mismatched.append(action_id)
        elif check == "unverified":
            unverified.append(action_id)
    if mismatched:
        return CheckResult(
            "executor_accounts", "warn",
            f"performed from the wrong account: {', '.join(mismatched)} — check the provider "
            f"(e.g. Sent mail) and correct it",
        )
    if unverified:
        return CheckResult("executor_accounts", "warn",
                           f"executed without a verified account: {', '.join(unverified)} — record-execution "
                           f"was run without --executor-account; check the provider that the right account acted")
    return CheckResult("executor_accounts", "pass", "every checked execution used the declared account")


def _check_spend_reservations(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Paid-call reservations that were never recorded or released."""
    try:
        from config_loader import load_config
        from spend import STALE_RESERVATION_HOURS, stale_reservations

        config = load_config(config_path, quiet=True)
        stale = stale_reservations(config) if config is not None else []
    except Exception as exc:
        return CheckResult("spend_reservations", "pass", f"not checked: {exc}")
    if stale:
        return CheckResult(
            "spend_reservations", "warn",
            f"{len(stale)} reservation(s) open over {STALE_RESERVATION_HOURS}h: {', '.join(stale)} — check the "
            f"provider's run history, then spend.py record --actual <cost> or spend.py release",
        )
    return CheckResult("spend_reservations", "pass", "no stale paid-call reservations")


def _check_monid_cli(fix: bool, data: dict[str, Any] | None, config_path: Path) -> CheckResult:
    """Paid data goes through Monid: MCP preferred, CLI as fallback (docs/MONID.md).

    Only looks for the ``monid`` executable; never runs it and never reads keys.
    The MCP connection lives in the agent's own settings, which the plugin
    cannot see, so it is described, not checked.
    """
    spend_cfg = (data or {}).get("spend") if isinstance(data, dict) else None
    if not (isinstance(spend_cfg, dict) and isinstance(spend_cfg.get("monid"), dict)):
        return CheckResult("monid", "pass", "not configured (no spend.monid section)")
    path = shutil.which("monid")
    cli = f"Monid CLI found at {path} (fallback)" if path else (
        "Monid CLI not installed (optional fallback: npm install -g @monid-ai/cli)")
    return CheckResult("monid", "pass",
                       f"Preferred: the Monid MCP tools in your agent (monid_discover / monid_inspect / monid_run); "
                       f"{cli}. Setup: docs/MONID.md")


CHECKS: list[Callable[[bool, dict[str, Any] | None, Path], CheckResult]] = [
    _check_break_glass, _check_approval_signing, _check_company_registry, _check_executor_accounts, _check_spend_reservations,
    _check_monid_cli,
    _check_plugin_root, _check_skills, _check_company_yaml, _check_required_sections,
    _check_assistant_name,
    _check_project_root, _check_yaml_stores, _check_google_workspace, _check_google_auth,
    _check_jurisdiction_pack, _check_config_file("drive-map.yaml"), _check_config_file("queries.yaml"),
    _check_signature, _check_wiki, _check_docuseal, _check_cron, _check_cron_prompts, _check_compile,
    _check_packages, _check_audit_runs,
    _check_briefing_archive,
    _check_workspace_provider, _check_composio, _check_m365, _check_google_mcp,
    _check_google_rest_deprecation,
    _check_webhook_config, _check_google_contacts, _check_state_files, _check_orphaned_executing,
    _check_capability_report, _check_smoke_test,
    _check_cron_skill_files, _check_stale_run, _check_unhonored_advancement, _check_workflow_crons_doc,
]


def run_checks(fix: bool = False, config: str | None = None) -> list[CheckResult]:
    # Auto-load plugin-root .env so the env-secret checks (composio/m365) see
    # secrets documented for .env. Shell env always wins; values never logged.
    load_dotenv_file()
    config_path = _config_path(config)
    data, _ = _parse_config(config_path)
    return [check(fix, data, config_path) for check in CHECKS]


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chief-of-Staff plugin health check")
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    parser.add_argument("--summary", action="store_true", help="Print one-line summary")
    parser.add_argument("--fix", action="store_true", help="Attempt safe fixes")
    parser.add_argument("--config", help="Path to company.yaml")
    args = parser.parse_args(argv)
    report = run_checks(fix=args.fix, config=args.config)
    payload = [asdict(r) for r in report]
    if args.json:
        print(json.dumps(payload, indent=2))
    elif args.summary:
        passed = sum(1 for r in report if r.status == "pass")
        warned = sum(1 for r in report if r.status == "warn")
        failed = sum(1 for r in report if r.status == "fail")
        fixed = sum(1 for r in report if r.fix_applied)
        overall = "READY" if failed == 0 and warned == 0 else ("READY WITH WARNINGS" if failed == 0 else "NOT READY")
        print(f"Chief-of-Staff: {overall}")
        print(f"  {passed} passed, {warned} warnings, {failed} failures" + (f", {fixed} fixed" if fixed else ""))
        if failed:
            fails = [r.name for r in report if r.status == "fail"]
            print(f"  Failures: {', '.join(fails)}")
        if warned:
            warns = [r.name for r in report if r.status == "warn"]
            print(f"  Warnings: {', '.join(warns)}")
    else:
        for r in report:
            icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}.get(r.status, "?")
            fix_note = " (fixed)" if r.fix_applied else ""
            print(f"{icon} {r.name}: {r.status} — {r.detail}{fix_note}")
    return 1 if any(r.status == "fail" for r in report) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
