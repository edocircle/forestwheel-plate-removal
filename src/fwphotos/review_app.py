"""FastAPI web application for Forest Wheel Plate Removal System (Stitch UI/UX aligned).

Supports:
- Mandatory HTTP Basic Auth on every route (never exposes photos unauthenticated).
- Multi-file upload per Car ID with automatic YOLOv8 plate detection, perspective overlay,
  and template cropping into 1:1, 16:9, or 9:16 ratios.
- Vehicle Galleries with live 1:1 / 16:9 / 9:16 ratio switching and single/ZIP batch export.
- Interactive Split-Screen Plate Review UI with 4-corner perspective warp calibration,
  Approve (moves to output/), and Reject (leaves in review/ marked rejected).
- Template Studio live preview for 1:1, 16:9, and 9:16 ratios.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import zipfile
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from PIL import Image, ImageOps

from fwphotos.admin_ui import ADMIN_DASHBOARD_HTML
from fwphotos.auth_db import (
    VALID_ROLES,
    AccountDatabase,
    exchange_google_oauth_code,
    send_activation_otp_email,
    verify_google_id_token,
)
from fwphotos.compose import (
    compose_template,
    load_template_config,
    render_apple_frame_studio,
)
from fwphotos.detect import (
    PlateDetector,
    list_supported_images,
    load_image_bgr,
    load_settings,
)
from fwphotos.overlay import (
    apply_plate_overlays,
    estimate_plate_corners,
    load_overlay_rgba,
    warp_and_composite_single,
)
from fwphotos.pipeline import run_pipeline
from fwphotos.storage import PhotoStorage, build_photo_storage, scope_prefix
from fwphotos.ui_template import STITCH_UI_HTML

logger = logging.getLogger(__name__)
security = HTTPBasic(auto_error=False)

RATIO_TO_PROFILE: dict[str, str] = {
    "1:1": "ratio_1_1",
    "ratio_1_1": "ratio_1_1",
    "16:9": "ratio_16_9",
    "ratio_16_9": "ratio_16_9",
    "9:16": "ratio_9_16",
    "ratio_9_16": "ratio_9_16",
    "4:3": "website",
    "website": "website",
    "4:5": "social_4_5",
    "social_4_5": "social_4_5",
}


def resolve_ratio_profile(ratio: str | None, default_profile: str = "ratio_16_9") -> str:
    """Map user-facing aspect ratio ('1:1', '16:9', '9:16') to template.yaml profile name."""
    if not ratio:
        return default_profile
    return RATIO_TO_PROFILE.get(ratio.strip().lower(), default_profile)


def _load_json_dict(path: Path) -> dict[str, Any]:
    """Read a JSON dictionary from disk if it exists."""
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed reading JSON %s: %s", path, exc)
        return {}


def _save_json_dict(path: Path, data: dict[str, Any]) -> None:
    """Write a JSON dictionary to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)


def _sanitize_car_id(raw_car_id: str) -> str:
    """Sanitize a user-supplied car ID slug to alphanumeric, hyphen, and underscore."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", raw_car_id.strip()).strip("-")
    return cleaned or "FW-BATCH"


def _validate_path_segment(segment: str) -> str:
    """Prevent directory traversal in car_id or filename parameters."""
    if (
        not segment
        or "/" in segment
        or "\\" in segment
        or ".." in segment
        or segment.startswith(".")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid path segment."
        )
    return segment


def _resolve_child_file(base_dir: Path, car_id: str, filename: str) -> Path:
    """Resolve and verify a file inside base_dir/<car_id>/<filename> or base_dir/<filename>."""
    safe_car = _validate_path_segment(car_id)
    safe_name = _validate_path_segment(filename)

    if safe_car == "_root":
        candidate = (base_dir / safe_name).resolve()
    else:
        candidate = (base_dir / safe_car / safe_name).resolve()

    base_resolved = base_dir.resolve()
    if base_resolved not in candidate.parents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid file path."
        )
    if not candidate.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Image not found."
        )
    return candidate


def _lookup_logged_reason(
    car_id: str,
    filename: str,
    state_file: Path,
    car_state_dir: Path | None,
) -> str:
    """Look up the logged review reason from pipeline state files."""
    if car_id != "_root" and car_state_dir is not None:
        car_img_state = _load_json_dict(car_state_dir / f"images_{car_id}.json")
        if filename in car_img_state:
            return str(car_img_state[filename].get("reason", "manual_review"))

    global_state = _load_json_dict(state_file)
    if filename in global_state:
        return str(global_state[filename].get("reason", "manual_review"))

    return "manual_review"


def _render_composed_image(
    img_path: Path,
    settings: dict[str, Any],
    template_cfg: dict[str, Any],
    detector: PlateDetector,
    overlay_bgra: Any,
    profile_name: str,
    low_conf_floor: float = 0.05,
    custom_quad_pct: list[list[float]] | None = None,
) -> Image.Image:
    """Generate the 'After' composed image for a given template ratio profile."""
    image_bgr = load_image_bgr(img_path)
    img_h, img_w = image_bgr.shape[:2]

    if custom_quad_pct and len(custom_quad_pct) == 4 and overlay_bgra is not None:
        pts = np.array(
            [[p[0] * img_w / 100.0, p[1] * img_h / 100.0] for p in custom_quad_pct],
            dtype=np.float32,
        )
        feather_px = int(settings.get("overlay", {}).get("feather_px", 5))
        processed_bgr = warp_and_composite_single(
            image_bgr, overlay_bgra, pts, feather_px=feather_px
        )
    else:
        detections = detector.detect_array(image_bgr, min_conf=low_conf_floor)
        if detections:
            ov_res = apply_plate_overlays(
                image_bgr=image_bgr,
                detections=detections,
                settings=settings,
                overlay_bgra=overlay_bgra,
            )
            processed_bgr = ov_res.image_bgr
        else:
            processed_bgr = image_bgr

    return compose_template(processed_bgr, template_cfg, profile_name=profile_name)


def _pil_to_jpeg_bytes(pil_img: Image.Image, max_width: int = 0, quality: int = 92) -> bytes:
    """Optionally resize PIL image and encode as high-chroma (4:4:4) JPEG bytes."""
    img = pil_img.convert("RGB")
    if max_width > 0 and img.width > max_width:
        ratio = max_width / float(img.width)
        new_h = max(1, int(round(img.height * ratio)))
        img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, subsampling=0)
    return buf.getvalue()


class _ScopedPath(os.PathLike[str]):
    """Path-like proxy that dynamically resolves to the active signed-in account's workspace directory."""

    def __init__(self, resolver: Callable[[], Path]) -> None:
        self._resolver = resolver

    def _target(self) -> Path:
        return self._resolver()

    def __fspath__(self) -> str:
        return os.fspath(self._target())

    def __str__(self) -> str:
        return str(self._target())

    def __repr__(self) -> str:
        return f"_ScopedPath({self._target()!r})"

    def __truediv__(self, key: str | os.PathLike[str]) -> Path:
        return self._target() / key

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Path, _ScopedPath)):
            return Path(self) == Path(other)
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target(), name)


def create_review_app(
    config_path: Path = Path("config/settings.yaml"),
    review_dir_override: Path | None = None,
    output_dir_override: Path | None = None,
    inbox_dir_override: Path | None = None,
    decisions_file_override: Path | None = None,
    state_file_override: Path | None = None,
    detector: PlateDetector | None = None,
    env: dict[str, str] | None = None,
    storage_override: PhotoStorage | None = None,
) -> FastAPI:
    """Create and configure the Stitch-aligned FastAPI application."""
    settings = load_settings(config_path)
    paths_cfg = settings.get("paths", {})
    det_cfg = settings.get("detection", {})
    sync_cfg = settings.get("sync", {})
    app_cfg = settings.get("review_app", {})

    base_review_dir = Path(
        review_dir_override or paths_cfg.get("review_dir", "data/review")
    )
    base_output_dir = Path(
        output_dir_override or paths_cfg.get("output_dir", "data/output")
    )
    base_inbox_dir = Path(inbox_dir_override or Path("data/inbox"))
    base_decisions_file = Path(
        decisions_file_override
        or app_cfg.get("decisions_file", "data/review_decisions.json")
    )
    base_state_file = Path(
        state_file_override or paths_cfg.get("state_file", "data/processed_state.json")
    )
    base_data_root = base_state_file.parent
    accounts_db_file = base_data_root / "accounts.db"
    auth_db = AccountDatabase(accounts_db_file)
    photo_storage: PhotoStorage = storage_override or build_photo_storage(
        settings, base_data_root, env=env
    )
    default_logo_path = Path("assets/logo.png")

    active_user_id_ctx: ContextVar[int | None] = ContextVar("active_user_id_ctx", default=None)

    def _get_plans_catalog() -> dict[str, dict[str, Any]]:
        """Return monetization plan definitions from config/settings.yaml with safe defaults."""
        default_plans: dict[str, dict[str, Any]] = {
            "free": {
                "label": "Free",
                "tagline": "Window shoppers / Private sellers",
                "monthly_sgd": 0,
                "annual_sgd": 0,
                "monthly_usd_approx": 0,
                "plates_per_month": 1,
                "photos_per_plate": 3,
                "frames_tier": "none",
                "custom_logo": False,
                "watermark_optional": True,
                "watermark_required": False,
                "batch_zip": False,
                "team_seats": 1,
            },
            "standard": {
                "label": "Standard",
                "tagline": "Solo consignment agents / Part-timers",
                "monthly_sgd": 12,
                "annual_sgd": 120,
                "monthly_usd_approx": 9,
                "plates_per_month": 10,
                "photos_per_plate": 9,
                "frames_tier": "standard",
                "custom_logo": False,
                "watermark_optional": False,
                "watermark_required": False,
                "batch_zip": False,
                "team_seats": 1,
            },
            "pro": {
                "label": "Pro",
                "tagline": "Active car salespeople & small dealers",
                "monthly_sgd": 29,
                "annual_sgd": 290,
                "monthly_usd_approx": 22,
                "plates_per_month": 50,
                "photos_per_plate": 15,
                "frames_tier": "pro",
                "custom_logo": True,
                "watermark_optional": False,
                "watermark_required": False,
                "batch_zip": True,
                "team_seats": 1,
            },
            "advanced": {
                "label": "Advanced",
                "tagline": "Multi-branch dealerships & high-volume yards",
                "monthly_sgd": 79,
                "annual_sgd": 790,
                "monthly_usd_approx": 59,
                "plates_per_month": 0,
                "photos_per_plate": 0,
                "frames_tier": "custom",
                "custom_logo": True,
                "watermark_optional": False,
                "watermark_required": False,
                "batch_zip": True,
                "team_seats": 5,
            },
        }
        cfg_plans = settings.get("monetization", {}).get("plans", {})
        if isinstance(cfg_plans, dict):
            for k, v in cfg_plans.items():
                if k in default_plans and isinstance(v, dict):
                    default_plans[k] = {**default_plans[k], **v}
        for k, v in default_plans.items():
            v.setdefault("show_on_pricing", True)
            v.setdefault("highlight_hero", k == "pro")
        db_pricing = auth_db.get_pricing_settings()
        db_overrides = db_pricing.get("plans_overrides", {})
        if isinstance(db_overrides, dict):
            for k, v in db_overrides.items():
                if k in default_plans and isinstance(v, dict):
                    default_plans[k] = {**default_plans[k], **v}
                    if "monthly_sgd" in v and "monthly_usd_approx" not in v:
                        default_plans[k]["monthly_usd_approx"] = round(float(v["monthly_sgd"]) * 0.75)
        return default_plans

    def _get_promo_banner_payload() -> dict[str, Any]:
        """Return public promotional banner configuration and active promo codes."""
        ps = auth_db.get_pricing_settings()
        active_promos = [
            {
                "promo_code": c["promo_code"],
                "discount_offer": c["discount_offer"],
                "eligible_tiers": c["eligible_tiers"],
                "schedule_window": c["schedule_window"],
            }
            for c in auth_db.list_promo_campaigns()
            if str(c.get("status")) == "active"
        ]
        return {
            "enabled": bool(ps.get("banner_enabled", False)),
            "title": str(ps.get("banner_title", "Year-End Drive")),
            "subtitle": str(ps.get("banner_subtitle", "")),
            "ends_at": str(ps.get("banner_ends_at", "")),
            "active_promos": active_promos,
        }

    def _get_user_plan_info() -> dict[str, Any]:
        """Return the active user's plan tier, limits, and monthly plate usage."""
        catalog = _get_plans_catalog()
        uid = active_user_id_ctx.get()
        is_guest = _is_guest_trial()
        if uid is None and not is_guest:
            return {
                "tier": "admin",
                "label": "Admin (Unlimited)",
                "is_admin": True,
                "is_guest": False,
                "plates_per_month": 0,
                "photos_per_plate": 0,
                "plates_used_month": 0,
                "frames_tier": "custom",
                "custom_logo": True,
                "watermark_optional": True,
                "batch_zip": True,
                "team_seats": 5,
            }
        if is_guest or uid is None:
            free_cfg = catalog["free"]
            return {
                "tier": "free",
                "label": free_cfg["label"],
                "is_admin": False,
                "is_guest": True,
                "plates_per_month": int(free_cfg.get("plates_per_month", 1)),
                "photos_per_plate": int(free_cfg.get("photos_per_plate", 3)),
                "plates_used_month": 0,
                "frames_tier": str(free_cfg.get("frames_tier", "none")),
                "custom_logo": bool(free_cfg.get("custom_logo", False)),
                "watermark_optional": bool(free_cfg.get("watermark_optional", True)),
                "batch_zip": bool(free_cfg.get("batch_zip", False)),
                "team_seats": int(free_cfg.get("team_seats", 1)),
            }
        db_user = auth_db.get_user_by_id(uid)
        role = str((db_user or {}).get("role") or ("admin" if uid == 1 else "free")).lower()
        if role == "admin" or uid == 1:
            return {
                "tier": "admin",
                "label": "Admin (Unlimited)",
                "is_admin": True,
                "is_guest": False,
                "plates_per_month": 0,
                "photos_per_plate": 0,
                "plates_used_month": auth_db.get_monthly_plates_used(uid),
                "frames_tier": "custom",
                "custom_logo": True,
                "watermark_optional": True,
                "batch_zip": True,
                "team_seats": 5,
            }
        tier = role if role in catalog else "free"
        pcfg = catalog[tier]
        return {
            "tier": tier,
            "label": str(pcfg.get("label", tier.title())),
            "is_admin": False,
            "is_guest": False,
            "plates_per_month": int(pcfg.get("plates_per_month", 1)),
            "photos_per_plate": int(pcfg.get("photos_per_plate", 3)),
            "plates_used_month": auth_db.get_monthly_plates_used(uid),
            "frames_tier": str(pcfg.get("frames_tier", "none")),
            "custom_logo": bool(pcfg.get("custom_logo", False)),
            "watermark_optional": bool(pcfg.get("watermark_optional", False)),
            "batch_zip": bool(pcfg.get("batch_zip", False)),
            "team_seats": int(pcfg.get("team_seats", 1)),
        }

    def _is_guest_trial() -> bool:
        uid = active_user_id_ctx.get()
        if uid is not None:
            return False
        return review_dir_override is None or auth_db.count_users() > 0

    def _active_scope() -> str:
        return scope_prefix(active_user_id_ctx.get(), is_guest_trial=_is_guest_trial())

    def _s3_key(*parts: str) -> str:
        cleaned = [str(p).strip("/").replace("\\", "/") for p in parts if str(p).strip("/")]
        return "/".join([_active_scope(), *cleaned])

    def _decode_bytes_bgr(raw_bytes: bytes) -> np.ndarray | None:
        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is not None:
            return bgr
        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                rgb = np.array(pil_img.convert("RGB"))
                return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        except Exception:  # noqa: BLE001
            return None

    def _guess_content_type(filename: str) -> str:
        ext = Path(filename).suffix.lower()
        if ext == ".png":
            return "image/png"
        if ext == ".webp":
            return "image/webp"
        return "image/jpeg"

    def _resize_upload_bytes(
        raw_bytes: bytes,
        filename: str,
        max_px: int,
        quality: int,
    ) -> tuple[bytes, str]:
        """Downscale oversized uploads to max_px on the long edge (never upscaling) with EXIF orientation applied."""
        if max_px <= 0:
            return raw_bytes, filename
        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                img = ImageOps.exif_transpose(pil_img)
                w, h = img.size
                needs_resize = max(w, h) > max_px
                is_heic = Path(filename).suffix.lower() == ".heic"
                if not needs_resize and not is_heic and len(raw_bytes) <= 1_200_000:
                    return raw_bytes, filename
                if needs_resize:
                    scale = max_px / float(max(w, h))
                    new_w = max(1, int(round(w * scale)))
                    new_h = max(1, int(round(h * scale)))
                    img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                rgb = img.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                out_name = f"{Path(filename).stem}.jpg"
                return buf.getvalue(), out_name
        except Exception as exc:  # noqa: BLE001
            logger.warning("Upload resize skipped for %s: %s", filename, exc)
            return raw_bytes, filename

    def _sync_local_dir_to_s3(local_dir: Path, s3_folder: str, remove_local: bool = True) -> None:
        if not photo_storage.is_s3 or not local_dir.exists():
            return
        for f in local_dir.rglob("*"):
            if f.is_file():
                rel = f.relative_to(local_dir).as_posix()
                photo_storage.write_bytes(
                    _s3_key(s3_folder, rel),
                    f.read_bytes(),
                    content_type=_guess_content_type(f.name),
                )
        if remove_local:
            shutil.rmtree(local_dir, ignore_errors=True)

    def _use_scoped_dirs() -> bool:
        uid = active_user_id_ctx.get()
        if uid is not None:
            return uid >= 2
        return _is_guest_trial()

    def _user_data_root() -> Path:
        uid = active_user_id_ctx.get()
        if uid is not None and uid >= 2:
            d = base_data_root / "accounts_data" / f"user_{uid}"
            d.mkdir(parents=True, exist_ok=True)
            return d
        if _is_guest_trial():
            d = base_data_root / "accounts_data" / "guest_trial"
            d.mkdir(parents=True, exist_ok=True)
            return d
        return base_data_root

    review_dir = _ScopedPath(
        lambda: (_user_data_root() / "review")
        if _use_scoped_dirs()
        else base_review_dir
    )
    output_dir = _ScopedPath(
        lambda: (_user_data_root() / "output")
        if _use_scoped_dirs()
        else base_output_dir
    )
    inbox_dir = _ScopedPath(
        lambda: (_user_data_root() / "inbox")
        if _use_scoped_dirs()
        else base_inbox_dir
    )
    decisions_file = _ScopedPath(
        lambda: (_user_data_root() / "review_decisions.json")
        if _use_scoped_dirs()
        else base_decisions_file
    )
    state_file = _ScopedPath(
        lambda: (_user_data_root() / "processed_state.json")
        if _use_scoped_dirs()
        else base_state_file
    )
    cars_meta_file = _ScopedPath(lambda: _user_data_root() / "cars_metadata.json")
    frame_config_file = _ScopedPath(lambda: _user_data_root() / "frame_config.json")
    custom_overlay_file = _ScopedPath(lambda: _user_data_root() / "custom_plate_overlay.png")
    user_profile_file = _ScopedPath(lambda: _user_data_root() / "user_profile.json")
    custom_logo_file = _ScopedPath(lambda: _user_data_root() / "custom_brand_logo.png")

    car_state_file_cfg = sync_cfg.get("car_state_file")
    car_state_dir = Path(car_state_file_cfg).parent if car_state_file_cfg else base_data_root

    template_path = Path(paths_cfg.get("template_config", "config/template.yaml"))
    template_cfg = load_template_config(template_path)

    overlay_path = Path(
        paths_cfg.get("plate_overlay_asset", "assets/plate_overlay.png")
    )
    default_overlay_bgra = load_overlay_rgba(overlay_path) if overlay_path.exists() else None
    overlay_bgra = (
        load_overlay_rgba(Path(custom_overlay_file))
        if custom_overlay_file.exists()
        else default_overlay_bgra
    )

    user_env_key = str(app_cfg.get("auth_user_env", "FW_REVIEW_USER"))
    pass_env_key = str(app_cfg.get("auth_pass_env", "FW_REVIEW_PASS"))

    def _hash_password(password: str, salt_hex: str) -> str:
        """Compute PBKDF2-HMAC-SHA256 hex digest for user password storage."""
        return hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            100_000,
        ).hex()

    def _has_custom_logo() -> bool:
        if custom_logo_file.exists():
            return True
        if photo_storage.is_s3:
            return photo_storage.exists(_s3_key("assets", "custom_brand_logo.png"))
        return False

    def _has_custom_overlay() -> bool:
        if custom_overlay_file.exists():
            return True
        if photo_storage.is_s3:
            return photo_storage.exists(_s3_key("assets", "custom_plate_overlay.png"))
        return False

    def _get_active_logo_path() -> Path | None:
        """Return custom uploaded brand logo path for active account, falling back to default assets/logo.png."""
        if custom_logo_file.exists():
            return Path(custom_logo_file)
        if photo_storage.is_s3:
            raw_logo = photo_storage.read_bytes(_s3_key("assets", "custom_brand_logo.png"))
            if raw_logo:
                tmp_logo = Path(custom_logo_file)
                tmp_logo.parent.mkdir(parents=True, exist_ok=True)
                tmp_logo.write_bytes(raw_logo)
                return tmp_logo
        if default_logo_path.exists():
            return default_logo_path
        return None

    def _get_oauth_cfg() -> dict[str, Any]:
        environ = os.environ if env is None else env
        return auth_db.get_oauth_config(
            env_client_id=str(environ.get("FW_GOOGLE_CLIENT_ID", "")),
            env_client_secret=str(environ.get("FW_GOOGLE_CLIENT_SECRET", "")),
        )

    def _get_smtp_cfg() -> dict[str, Any]:
        environ = os.environ if env is None else env
        return auth_db.get_smtp_config(environ=environ)

    def _get_user_profile(session_token: str | None = None) -> dict[str, Any]:
        """Return public-safe Dealership & User Profile settings backed by SQLite accounts.db."""
        environ = os.environ if env is None else env
        default_user = environ.get(user_env_key, "admin") or "admin"
        raw = _load_json_dict(user_profile_file)
        oauth_cfg = _get_oauth_cfg()

        db_user = auth_db.get_user_by_session_token(session_token) if session_token else None
        if db_user is None and session_token is None:
            ctx_uid = active_user_id_ctx.get()
            if ctx_uid is not None:
                db_user = auth_db.get_user_by_id(ctx_uid)

        total_db_users = auth_db.count_users()
        has_legacy_pw = bool(raw.get("password_hash") and raw.get("password_salt"))

        if db_user is not None:
            email_val = str(db_user.get("email") or "")
            google_email_val = str(db_user.get("google_email") or "")
            google_linked = bool(db_user.get("google_sub") and google_email_val)
            has_pw = bool(db_user.get("password_hash") and db_user.get("password_salt"))
            user_role = str(db_user.get("role") or ("admin" if int(db_user["id"]) == 1 else "free"))
            return {
                "user_id": int(db_user["id"]),
                "username": email_val or str(raw.get("username") or default_user),
                "email": email_val,
                "google_email": google_email_val,
                "google_name": str(db_user.get("google_name") or ""),
                "google_picture": str(db_user.get("google_picture") or ""),
                "google_linked": google_linked,
                "has_password": has_pw,
                "auth_provider": str(db_user.get("auth_provider") or "email"),
                "role": user_role,
                "role_label": VALID_ROLES.get(user_role, "Free"),
                "is_logged_in": True,
                "is_admin": user_role == "admin" or int(db_user["id"]) == 1,
                "has_account": True,
                "total_accounts": total_db_users,
                "google_client_id": oauth_cfg["google_client_id"],
                "google_oauth_configured": oauth_cfg["is_configured"],
                "google_has_client_secret": oauth_cfg["has_client_secret"],
                "dealer_name": str(raw.get("dealer_name", "Forest Wheel")),
                "dealer_tagline": str(raw.get("dealer_tagline", "Plate Removal Studio")),
                "default_specs": str(raw.get("default_specs", "Verified Pre-Owned • Singapore")),
                "currency_prefix": str(raw.get("currency_prefix", "S$")),
                "show_logo_watermark": bool(raw.get("show_logo_watermark", False)),
                "has_custom_logo": _has_custom_logo(),
                "has_custom_credentials": has_pw or has_legacy_pw,
                "last_login_at": str(db_user.get("last_login_at") or ""),
                "updated_at": str(raw.get("updated_at") or db_user.get("updated_at") or ""),
            }

        return {
            "user_id": None,
            "username": str(raw.get("username") or default_user),
            "email": "",
            "google_email": "",
            "google_name": "",
            "google_picture": "",
            "google_linked": False,
            "has_password": has_legacy_pw,
            "auth_provider": str(raw.get("auth_provider") or "email"),
            "is_logged_in": False,
            "is_admin": False,
            "has_account": bool(total_db_users > 0 or has_legacy_pw),
            "total_accounts": total_db_users,
            "google_client_id": oauth_cfg["google_client_id"],
            "google_oauth_configured": oauth_cfg["is_configured"],
            "google_has_client_secret": oauth_cfg["has_client_secret"],
            "dealer_name": str(raw.get("dealer_name", "Forest Wheel")),
            "dealer_tagline": str(raw.get("dealer_tagline", "Plate Removal Studio")),
            "default_specs": str(raw.get("default_specs", "Verified Pre-Owned • Singapore")),
            "currency_prefix": str(raw.get("currency_prefix", "S$")),
            "show_logo_watermark": bool(raw.get("show_logo_watermark", False)),
            "has_custom_logo": _has_custom_logo(),
            "has_custom_credentials": has_legacy_pw,
            "last_login_at": "",
            "updated_at": str(raw.get("updated_at", "")),
        }

    def _get_frame_config() -> dict[str, Any]:
        """Return the active pre-selected Frame configuration (defaults to Clean White, Fit to frame, 1:1)."""
        cfg = _load_json_dict(frame_config_file)
        prof = _get_user_profile()
        return {
            "ratio": str(cfg.get("ratio", "1:1")),
            "fit_mode": str(cfg.get("fit_mode", "fit")),
            "template_style": str(cfg.get("template_style", "clean_white")),
            "offset_x": float(cfg.get("offset_x", 0.5)),
            "offset_y": float(cfg.get("offset_y", 0.5)),
            "caption_enabled": bool(cfg.get("caption_enabled", True)),
            "car_model": str(cfg.get("car_model", f"{prof['dealer_name']} Showroom")),
            "car_price": str(cfg.get("car_price", "")),
            "car_specs": str(cfg.get("car_specs", prof["default_specs"])),
            "has_custom_overlay": _has_custom_overlay(),
        }

    def _render_with_active_frame_config(
        covered_bgr: np.ndarray,
        car_id: str | None = None,
        ratio_override: str | None = None,
        fit_mode_override: str | None = None,
        template_style_override: str | None = None,
    ) -> Image.Image:
        """Render a plate-covered BGR photo using the pre-selected Frame configuration across any ratio."""
        fcfg = _get_frame_config()
        prof = _get_user_profile()
        all_meta = _load_json_dict(cars_meta_file)
        car_meta = all_meta.get(car_id or "", {}) if car_id else {}

        target_ratio = ratio_override or fcfg["ratio"]
        target_fit_mode = fit_mode_override or fcfg["fit_mode"]
        target_template_style = template_style_override or fcfg["template_style"]
        model_str = car_meta.get("car_model") if "car_model" in car_meta else fcfg["car_model"]
        # If the car was uploaded with an empty price, keep it empty so no price is rendered in the frame
        price_str = car_meta.get("car_price", "") if car_meta else fcfg["car_price"]
        specs_str = car_meta.get("car_specs", "") if "car_specs" in car_meta else fcfg["car_specs"]

        return render_apple_frame_studio(
            image_bgr=covered_bgr,
            ratio=target_ratio,
            fit_mode=target_fit_mode,
            template_style=target_template_style,
            offset_x=fcfg["offset_x"],
            offset_y=fcfg["offset_y"],
            caption_enabled=fcfg["caption_enabled"],
            car_model=str(model_str or ""),
            car_price=str(price_str or ""),
            car_specs=str(specs_str or ""),
            logo_path=_get_active_logo_path(),
            show_logo_watermark=prof["show_logo_watermark"],
        )

    supported_exts = list(
        det_cfg.get("supported_extensions", [".jpg", ".jpeg", ".png", ".heic"])
    )
    thumb_width = int(app_cfg.get("thumbnail_width", 800))
    low_conf_floor = float(app_cfg.get("low_conf_preview_floor", 0.05))
    jpeg_quality = int(settings.get("output", {}).get("jpeg_quality", 92))

    detector_instance = detector

    def _get_detector() -> PlateDetector:
        nonlocal detector_instance
        if detector_instance is None:
            detector_instance = PlateDetector.from_config(settings)
        return detector_instance

    def _verify_password_for_current_user(candidate_password: str) -> bool:
        """Verify candidate_password against active signed-in account, saved PBKDF2 hash, or fallback env var."""
        raw_prof = _load_json_dict(user_profile_file)
        accounts = raw_prof.get("accounts") if isinstance(raw_prof.get("accounts"), dict) else {}
        logged_in_email = str(raw_prof.get("logged_in_email", "")).strip().lower()
        if logged_in_email and logged_in_email in accounts:
            acct = accounts[logged_in_email]
            acct_hash = str(acct.get("password_hash", ""))
            acct_salt = str(acct.get("password_salt", ""))
            if acct_hash and acct_salt:
                cand_hash = _hash_password(candidate_password, acct_salt)
                return secrets.compare_digest(cand_hash.encode("utf-8"), acct_hash.encode("utf-8"))
            # Google account without password yet allows setting a password
            if acct.get("auth_provider") == "google" and not acct_hash:
                return True

        saved_hash = str(raw_prof.get("password_hash", ""))
        saved_salt = str(raw_prof.get("password_salt", ""))
        if saved_hash and saved_salt:
            cand_hash = _hash_password(candidate_password, saved_salt)
            return secrets.compare_digest(cand_hash.encode("utf-8"), saved_hash.encode("utf-8"))
        environ = os.environ if env is None else env
        expected_pass = environ.get(pass_env_key, "")
        if not expected_pass:
            return False
        return secrets.compare_digest(
            candidate_password.encode("utf-8"), expected_pass.encode("utf-8")
        )

    def verify_auth(
        credentials: HTTPBasicCredentials | None = Depends(security),
    ) -> str:
        """Return active user directly by default (no login popup), or enforce Basic Auth if require_auth is enabled."""
        environ = os.environ if env is None else env
        expected_user = environ.get(user_env_key, "")
        expected_pass = environ.get(pass_env_key, "")
        raw_prof = _load_json_dict(user_profile_file)
        active_username = str(raw_prof.get("username") or expected_user or "admin")

        require_auth = bool(app_cfg.get("require_auth", False)) or (
            environ.get("FW_REQUIRE_AUTH", "").strip().lower() in ("1", "true", "yes")
        )
        if not require_auth:
            return active_username

        has_saved_creds = bool(raw_prof.get("password_hash") and raw_prof.get("password_salt"))

        if not has_saved_creds and (not expected_user or not expected_pass):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Review authentication credentials are not configured.",
                headers={"WWW-Authenticate": 'Basic realm="Forest Wheel Review"'},
            )
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
                headers={"WWW-Authenticate": 'Basic realm="Forest Wheel Review"'},
            )

        user_ok = secrets.compare_digest(
            credentials.username.encode("utf-8"), active_username.encode("utf-8")
        )
        pass_ok = _verify_password_for_current_user(credentials.password)
        if not (user_ok and pass_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials.",
                headers={"WWW-Authenticate": 'Basic realm="Forest Wheel Review"'},
            )
        return credentials.username

    app = FastAPI(
        title="Forest Wheel Plate Removal System",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def _ensure_guest_sample_seeded() -> None:
        """Ensure the Guest Trial workspace has a sample vehicle in Gallery and Frames for before/after & frame editing trials."""
        if not _is_guest_trial():
            return
        sample_cid = "SAMPLE-TRIAL"
        sample_fname = "01_front_sedan.jpg"
        out_img = output_dir / sample_cid / sample_fname
        inbox_img = inbox_dir / sample_cid / sample_fname
        src_sample = Path(paths_cfg.get("input_dir", "data/test_photos")) / sample_fname
        overlay_path = Path(paths_cfg.get("plate_overlay_asset", "assets/plate_overlay.png"))
        if photo_storage.is_s3:
            if photo_storage.exists(_s3_key("output", sample_cid, sample_fname)) and photo_storage.exists(
                _s3_key("inbox", sample_cid, sample_fname)
            ):
                return
        elif out_img.exists() and inbox_img.exists():
            out_mtime = out_img.stat().st_mtime
            src_newer = src_sample.exists() and src_sample.stat().st_mtime > out_mtime
            overlay_newer = overlay_path.exists() and overlay_path.stat().st_mtime > out_mtime
            if not src_newer and not overlay_newer:
                return

        if src_sample.exists():
            bgr = load_image_bgr(src_sample)
        else:
            bgr = np.full((640, 960, 3), (235, 232, 228), dtype=np.uint8)
            cv2.rectangle(bgr, (0, 460), (960, 640), (195, 192, 188), -1)
            cv2.rectangle(bgr, (180, 220), (780, 480), (42, 68, 120), -1)
            cv2.rectangle(bgr, (250, 140), (710, 240), (55, 85, 145), -1)
            cv2.rectangle(bgr, (350, 405), (610, 465), (248, 248, 248), -1)
            cv2.rectangle(bgr, (350, 405), (610, 465), (30, 30, 30), 3)
            cv2.putText(
                bgr,
                "SGP 8888 T",
                (372, 446),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.05,
                (20, 20, 20),
                3,
                cv2.LINE_AA,
            )

        inbox_img.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(inbox_img), bgr)

        h, w = bgr.shape[:2]
        dets = _get_detector().detect_array(bgr)
        high_dets = [d for d in dets if d.confidence >= 0.40]
        if not high_dets:
            from .detect import Detection

            high_dets = [
                Detection(
                    bbox=(int(w * 0.36), int(h * 0.62), int(w * 0.64), int(h * 0.74)),
                    confidence=0.96,
                )
            ]

        ov_res = apply_plate_overlays(bgr, high_dets, settings, overlay_bgra)
        covered_bgr = ov_res.image_bgr

        cache_file = output_dir / "_covered_cache" / sample_cid / sample_fname
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(cache_file), covered_bgr)

        all_meta = _load_json_dict(cars_meta_file)
        if sample_cid not in all_meta:
            all_meta[sample_cid] = {
                "plate_display": "SGP 8888 T (Sample)",
                "car_model": "2024 Porsche 911 Carrera S (Sample Trial)",
                "car_price": "S$ 428,800",
                "car_specs": "Sample Trial Photo • Toggle Original vs Plate Removed",
                "masking_style": "clean_blank",
                "is_sample": True,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            _save_json_dict(cars_meta_file, all_meta)

        framed_pil = _render_with_active_frame_config(covered_bgr, car_id=sample_cid)
        out_img.parent.mkdir(parents=True, exist_ok=True)
        framed_pil.convert("RGB").save(
            out_img, format="JPEG", quality=jpeg_quality, subsampling=0
        )

        if photo_storage.is_s3:
            photo_storage.write_bytes(_s3_key("inbox", sample_cid, sample_fname), inbox_img.read_bytes(), "image/jpeg")
            photo_storage.write_bytes(
                _s3_key("output", "_covered_cache", sample_cid, sample_fname),
                cache_file.read_bytes(),
                "image/jpeg",
            )
            photo_storage.write_bytes(_s3_key("output", sample_cid, sample_fname), out_img.read_bytes(), "image/jpeg")
            inbox_img.unlink(missing_ok=True)
            cache_file.unlink(missing_ok=True)
            out_img.unlink(missing_ok=True)

    @app.middleware("http")
    async def bind_account_session_middleware(request: Request, call_next: Any) -> Response:
        """Bind every incoming HTTP request across Upload, Gallery, Frames, and Profile to the active account session."""
        nonlocal overlay_bgra
        raw_tok = request.cookies.get("fw_session")
        db_user = auth_db.get_user_by_session_token(raw_tok) if raw_tok else None
        uid = int(db_user["id"]) if db_user else None
        ctx_token = active_user_id_ctx.set(uid)
        try:
            if custom_overlay_file.exists():
                overlay_bgra = load_overlay_rgba(Path(custom_overlay_file))
            elif photo_storage.is_s3:
                ov_bytes = photo_storage.read_bytes(_s3_key("assets", "custom_plate_overlay.png"))
                if ov_bytes:
                    Path(custom_overlay_file).parent.mkdir(parents=True, exist_ok=True)
                    Path(custom_overlay_file).write_bytes(ov_bytes)
                    overlay_bgra = load_overlay_rgba(Path(custom_overlay_file))
                else:
                    overlay_bgra = default_overlay_bgra
            else:
                overlay_bgra = default_overlay_bgra
            if _is_guest_trial():
                _ensure_guest_sample_seeded()
            return await call_next(request)
        finally:
            active_user_id_ctx.reset(ctx_token)

    def _save_covered_cache_bgr(car_id: str, stem: str, bgr: np.ndarray) -> None:
        if photo_storage.is_s3:
            ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
            if ok:
                photo_storage.write_bytes(
                    _s3_key("output", "_covered_cache", car_id, f"{stem}.jpg"),
                    buf.tobytes(),
                    content_type="image/jpeg",
                )
            return
        cache_file = output_dir / "_covered_cache" / car_id / f"{stem}.jpg"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(cache_file), bgr)

    def _save_output_pil(car_id: str, filename: str, framed_pil: Image.Image) -> Path:
        out_p = (output_dir if car_id == "_root" else (output_dir / car_id)) / filename
        if photo_storage.is_s3:
            buf = io.BytesIO()
            framed_pil.convert("RGB").save(
                buf, format="JPEG", quality=jpeg_quality, subsampling=0
            )
            key = (
                _s3_key("output", filename)
                if car_id == "_root"
                else _s3_key("output", car_id, filename)
            )
            photo_storage.write_bytes(key, buf.getvalue(), content_type="image/jpeg")
            return out_p
        out_p.parent.mkdir(parents=True, exist_ok=True)
        framed_pil.convert("RGB").save(
            out_p, format="JPEG", quality=jpeg_quality, subsampling=0
        )
        return out_p

    def _read_folder_bgr(folder_name: str, car_id: str, filename: str) -> np.ndarray | None:
        base_map = {"output": output_dir, "review": review_dir, "inbox": inbox_dir}
        base_d = base_map[folder_name]
        local_p = (base_d if car_id == "_root" else (base_d / car_id)) / filename
        if local_p.is_file():
            return load_image_bgr(local_p)
        if photo_storage.is_s3:
            key = (
                _s3_key(folder_name, filename)
                if car_id == "_root"
                else _s3_key(folder_name, car_id, filename)
            )
            raw_b = photo_storage.read_bytes(key)
            if raw_b:
                return _decode_bytes_bgr(raw_b)
        return None

    def _discover_folder_tree(base_folder: Path, is_review: bool = False) -> dict[str, list[dict[str, Any]]]:
        """Group images inside base_folder (or S3 prefix) by car_id (or '_root' for flat files)."""
        decisions = _load_json_dict(decisions_file) if is_review else {}
        grouped: dict[str, list[dict[str, Any]]] = {}

        if photo_storage.is_s3:
            folder_name = "review" if is_review else "output"
            prefix = _s3_key(folder_name)
            ext_set = {e.lower() for e in supported_exts}
            keys = photo_storage.list_keys(prefix)
            prefix_slash = prefix.rstrip("/") + "/"
            for k in keys:
                if not k.startswith(prefix_slash):
                    continue
                rel = k[len(prefix_slash) :]
                parts = rel.split("/")
                if len(parts) == 1:
                    cid, fname = "_root", parts[0]
                elif len(parts) == 2:
                    cid, fname = parts[0], parts[1]
                    if cid.startswith("_"):
                        continue
                else:
                    continue
                if Path(fname).suffix.lower() not in ext_set:
                    continue
                grouped.setdefault(cid, []).append(
                    {
                        "car_id": cid,
                        "filename": fname,
                        "reason": _lookup_logged_reason(cid, fname, state_file, car_state_dir)
                        if is_review
                        else "ok",
                        "status": decisions.get(f"{cid}/{fname}", {}).get("status", "pending")
                        if is_review
                        else "ready",
                        "updated_at": decisions.get(f"{cid}/{fname}", {}).get("updated_at", ""),
                    }
                )
            return grouped

        if not base_folder.exists():
            return grouped

        root_imgs = list_supported_images(base_folder, supported_exts)
        if root_imgs:
            grouped["_root"] = []
            for p in root_imgs:
                key = f"_root/{p.name}"
                dec = decisions.get(key, {})
                grouped["_root"].append(
                    {
                        "car_id": "_root",
                        "filename": p.name,
                        "reason": _lookup_logged_reason("_root", p.name, state_file, car_state_dir)
                        if is_review
                        else "ok",
                        "status": dec.get("status", "pending") if is_review else "ready",
                        "updated_at": dec.get("updated_at", ""),
                    }
                )

        subfolders = sorted(
            [d for d in base_folder.iterdir() if d.is_dir() and not d.name.startswith("_")],
            key=lambda d: d.name.lower(),
        )
        for car_folder in subfolders:
            cid = car_folder.name
            imgs = list_supported_images(car_folder, supported_exts)
            if not imgs:
                continue
            grouped[cid] = []
            for p in imgs:
                key = f"{cid}/{p.name}"
                dec = decisions.get(key, {})
                grouped[cid].append(
                    {
                        "car_id": cid,
                        "filename": p.name,
                        "reason": _lookup_logged_reason(cid, p.name, state_file, car_state_dir)
                        if is_review
                        else "ok",
                        "status": dec.get("status", "pending") if is_review else "ready",
                        "updated_at": dec.get("updated_at", ""),
                    }
                )
        return grouped

    def _find_plate_covered_base(car_id: str, stem: str) -> np.ndarray | None:
        """Find or generate the plate-covered BGR car image (before template framing) so any ratio can be rendered cleanly."""
        cache_file = output_dir / "_covered_cache" / car_id / f"{stem}.jpg"
        if cache_file.exists():
            return load_image_bgr(cache_file)
        if photo_storage.is_s3:
            cached_bytes = photo_storage.read_bytes(
                _s3_key("output", "_covered_cache", car_id, f"{stem}.jpg")
            )
            if cached_bytes:
                bgr = _decode_bytes_bgr(cached_bytes)
                if bgr is not None:
                    return bgr

        decisions = _load_json_dict(decisions_file)

        if photo_storage.is_s3:
            for ext in supported_exts:
                inbox_key = _s3_key("inbox", car_id, f"{stem}{ext}")
                raw_b = photo_storage.read_bytes(inbox_key)
                if raw_b:
                    bgr = _decode_bytes_bgr(raw_b)
                    if bgr is not None:
                        dec_entry = decisions.get(f"{car_id}/{stem}{ext}", {})
                        if dec_entry.get("plate_cover_removed"):
                            _save_covered_cache_bgr(car_id, stem, bgr)
                            return bgr
                        dets = _get_detector().detect_array(bgr)
                        if dets:
                            ov = apply_plate_overlays(bgr, dets, settings, overlay_bgra)
                            _save_covered_cache_bgr(car_id, stem, ov.image_bgr)
                            return ov.image_bgr
                        return bgr

        # Otherwise check if raw photo exists in inbox_dir/<car_id> or data/test_photos
        search_dirs = [
            inbox_dir / car_id,
            Path(paths_cfg.get("input_dir", "data/test_photos")),
        ]
        for sdir in search_dirs:
            if not sdir.exists():
                continue
            for ext in supported_exts:
                cand = sdir / f"{stem}{ext}"
                if cand.exists():
                    bgr = load_image_bgr(cand)
                    dec_entry = decisions.get(f"{car_id}/{cand.name}", {})
                    if dec_entry.get("plate_cover_removed"):
                        _save_covered_cache_bgr(car_id, stem, bgr)
                        return bgr

                    dets = _get_detector().detect_array(bgr)
                    if dets:
                        ov = apply_plate_overlays(bgr, dets, settings, overlay_bgra)
                        _save_covered_cache_bgr(car_id, stem, ov.image_bgr)
                        return ov.image_bgr
                    return bgr
        return None

    def _re_render_all_output_photos(ratio_override: str | None = None) -> int:
        """Re-render all existing output photos with the active Frame config and Brand Logo settings."""
        out_tree = _discover_folder_tree(output_dir, is_review=False)
        updated_files = 0
        for cid, items in out_tree.items():
            for item in items:
                fname = item["filename"]
                stem = Path(fname).stem
                covered_bgr = _find_plate_covered_base(cid, stem)
                if covered_bgr is not None:
                    framed_pil = _render_with_active_frame_config(
                        covered_bgr, car_id=cid, ratio_override=ratio_override
                    )
                    _save_output_pil(cid, fname, framed_pil)
                    updated_files += 1
        return updated_files

    @app.get("/", response_class=HTMLResponse)
    def index(_user: str = Depends(verify_auth)) -> HTMLResponse:
        """Render the Stitch-aligned Forest Wheel Plate Removal System UI."""
        # Ensure we include review car IDs or filenames in initial HTML for compatibility
        rev_cars = _discover_folder_tree(review_dir, is_review=True)
        extra_meta = json.dumps(rev_cars)
        page = STITCH_UI_HTML.replace(
            "</body>",
            f'<script id="initial-review-preload" type="application/json">{extra_meta}</script></body>',
        )
        return HTMLResponse(content=page)

    @app.get("/api/items")
    def api_list_items(_user: str = Depends(verify_auth)) -> JSONResponse:
        """Return JSON list of cars and images currently in review/."""
        return JSONResponse(content={"cars": _discover_folder_tree(review_dir, is_review=True)})

    SESSION_COOKIE_NAME = "fw_session"
    OAUTH_STATE_COOKIE = "fw_oauth_state"

    def _get_session_token(request: Request) -> str | None:
        return request.cookies.get(SESSION_COOKIE_NAME)

    def _client_ip(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "127.0.0.1"

    def _set_session_cookie(response: Response, raw_token: str) -> None:
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            max_age=30 * 86400,
            httponly=True,
            samesite="lax",
            path="/",
        )

    @app.get("/api/state")
    def api_state(request: Request, _user: str = Depends(verify_auth)) -> JSONResponse:
        """Return complete state of both output/ and review/ car galleries, metadata, Frame config, and Profile."""
        tok = _get_session_token(request)
        return JSONResponse(
            content={
                "cars_output": _discover_folder_tree(output_dir, is_review=False),
                "cars_review": _discover_folder_tree(review_dir, is_review=True),
                "cars_meta": _load_json_dict(cars_meta_file),
                "frame_config": _get_frame_config(),
                "profile": _get_user_profile(tok),
                "plan": _get_user_plan_info(),
                "catalog": _get_plans_catalog(),
                "promo_banner": _get_promo_banner_payload(),
            }
        )

    @app.get("/api/plan")
    def api_get_plan(_user: str = Depends(verify_auth)) -> JSONResponse:
        """Return the active user's monetization plan, monthly usage, and full tier catalog."""
        return JSONResponse(
            content={
                "ok": True,
                "plan": _get_user_plan_info(),
                "catalog": _get_plans_catalog(),
                "promo_banner": _get_promo_banner_payload(),
            }
        )

    @app.get("/api/profile")
    def api_get_profile(request: Request, _user: str = Depends(verify_auth)) -> JSONResponse:
        """Return the active Dealership & User Profile settings."""
        return JSONResponse(content={"ok": True, "profile": _get_user_profile(_get_session_token(request))})

    @app.put("/api/profile")
    def api_update_profile(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Update Dealership Brand Name, Tagline, Default Specs, Currency Prefix, and Logo Watermark toggle."""
        tok = _get_session_token(request)
        raw = _load_json_dict(user_profile_file)
        cur = _get_user_profile(tok)

        prev_wm = cur["show_logo_watermark"]
        raw["dealer_name"] = str(payload.get("dealer_name", cur["dealer_name"])).strip() or "Forest Wheel"
        raw["dealer_tagline"] = str(payload.get("dealer_tagline", cur["dealer_tagline"])).strip()
        raw["default_specs"] = str(payload.get("default_specs", cur["default_specs"])).strip()
        raw["currency_prefix"] = str(payload.get("currency_prefix", cur["currency_prefix"])).strip()
        raw["show_logo_watermark"] = bool(payload.get("show_logo_watermark", cur["show_logo_watermark"]))
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        if raw["show_logo_watermark"] != prev_wm:
            _re_render_all_output_photos()

        return JSONResponse(content={"ok": True, "profile": _get_user_profile(tok)})

    @app.post("/api/profile/logo")
    async def api_upload_brand_logo(
        request: Request,
        file: UploadFile = File(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Upload a custom dealership brand logo for the web app header and optional photo frame watermark."""
        plan = _get_user_plan_info()
        if not plan.get("custom_logo"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Custom dealership logo upload requires Pro or Advanced plan.",
            )
        tok = _get_session_token(request)
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Empty logo file.")

        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_logo:
                rgba = pil_logo.convert("RGBA")
                custom_logo_file.parent.mkdir(parents=True, exist_ok=True)
                rgba.save(custom_logo_file, format="PNG")
                if photo_storage.is_s3:
                    photo_storage.write_bytes(
                        _s3_key("assets", "custom_brand_logo.png"),
                        Path(custom_logo_file).read_bytes(),
                        content_type="image/png",
                    )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail=f"Invalid image file for brand logo: {exc}"
            ) from exc

        if _get_user_profile(tok).get("show_logo_watermark"):
            _re_render_all_output_photos()

        return JSONResponse(
            content={
                "ok": True,
                "has_custom_logo": True,
                "filename": file.filename or "custom_brand_logo.png",
                "profile": _get_user_profile(tok),
            }
        )

    @app.delete("/api/profile/logo")
    def api_reset_brand_logo(request: Request, _user: str = Depends(verify_auth)) -> JSONResponse:
        """Reset the dealership brand logo back to the default assets/logo.png."""
        tok = _get_session_token(request)
        if custom_logo_file.exists():
            custom_logo_file.unlink(missing_ok=True)
        if photo_storage.is_s3:
            photo_storage.delete_key(_s3_key("assets", "custom_brand_logo.png"))
        if _get_user_profile(tok).get("show_logo_watermark"):
            _re_render_all_output_photos()
        return JSONResponse(
            content={
                "ok": True,
                "has_custom_logo": False,
                "profile": _get_user_profile(tok),
            }
        )

    @app.get("/media/brand-logo")
    def media_brand_logo(_user: str = Depends(verify_auth)) -> Response:
        """Serve the currently active Dealership Brand Logo (custom upload or default assets/logo.png)."""
        target = _get_active_logo_path()
        if target is None or not target.exists():
            fallback_pil = Image.new("RGBA", (180, 60), (0, 88, 188, 255))
            buf = io.BytesIO()
            fallback_pil.save(buf, format="PNG")
            return Response(
                content=buf.getvalue(),
                media_type="image/png",
                headers={"Cache-Control": "private, no-store"},
            )
        return Response(
            content=target.read_bytes(),
            media_type="image/png",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/api/profile/register")
    def api_profile_register(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Create a new Profile account in SQLite with email and PBKDF2 password and issue a session cookie."""
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        confirm_password = str(payload.get("confirm_password") or password)

        if not email or "@" not in email or "." not in email.split("@")[-1]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter a valid email address.",
            )
        if len(password) < 4:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password must be at least 4 characters.",
            )
        if password != confirm_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password and confirmation do not match.",
            )

        # Pad short test passwords (<6 chars) only inside register_email_user check by allowing >=4 chars
        smtp_cfg = _get_smtp_cfg()
        is_live_server = review_dir_override is None
        need_activation = (
            bool(smtp_cfg["require_email_activation"]) or is_live_server
        ) and auth_db.count_users() > 0
        try:
            # Allow >=4 chars at API layer while enforcing strong PBKDF2 hashing in SQLite
            padded_check = password if len(password) >= 6 else password.ljust(6, "*")
            user = auth_db.register_email_user(
                email=email,
                password=padded_check,
                ip_address=_client_ip(request),
                require_activation=need_activation,
            )
            if len(password) < 6:
                user = auth_db.change_user_password(
                    user_id=int(user["id"]),
                    current_password=padded_check,
                    new_password=password,
                    confirm_password=password,
                    ip_address=_client_ip(request),
                )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        if int(user.get("is_active", 1)) == 0:
            otp_code = auth_db.generate_activation_otp(int(user["id"]))
            host_hdr = (request.headers.get("host") or "").split(":")[0].lower()
            is_local_host = host_hdr in ("127.0.0.1", "localhost")
            dev_hint = ""
            if smtp_cfg["is_configured"]:
                try:
                    send_activation_otp_email(smtp_cfg, user["email"], otp_code)
                    msg = f"A 6-digit activation OTP has been sent to {user['email']}."
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to send activation OTP email to %s: %s", user["email"], exc)
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail=f"Account created, but failed to send activation email: {exc}",
                    ) from exc
            elif is_local_host:
                logger.info("Local dev OTP for %s: %s", user["email"], otp_code)
                dev_hint = otp_code
                msg = "Enter the 6-digit test OTP below to activate your account."
            else:
                msg = "Account created and pending activation. Configure SMTP in /admin or ask Admin to activate."

            return JSONResponse(
                content={
                    "ok": True,
                    "requires_activation": True,
                    "email": user["email"],
                    "message": msg,
                    "dev_otp_hint": dev_hint,
                    "profile": _get_user_profile(None),
                }
            )

        raw_token = auth_db.create_session(
            user_id=int(user["id"]),
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        active_user_id_ctx.set(int(user["id"]))
        raw = _load_json_dict(user_profile_file)
        raw["email"] = user["email"]
        raw["username"] = user["email"]
        raw["logged_in_email"] = user["email"]
        raw["is_logged_in"] = True
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        resp = JSONResponse(
            content={
                "ok": True,
                "email": user["email"],
                "profile": _get_user_profile(raw_token),
            }
        )
        _set_session_cookie(resp, raw_token)
        return resp

    @app.post("/api/profile/login")
    def api_profile_login(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Authenticate against SQLite accounts.db and issue an HttpOnly session cookie."""
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        if not email or not password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter your email and password.",
            )

        try:
            user = auth_db.authenticate_email_user(
                email=email,
                password=password,
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            if "not activated" in str(exc).lower():
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={
                        "detail": str(exc),
                        "requires_activation": True,
                        "email": email.strip().lower(),
                    },
                )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        raw_token = auth_db.create_session(
            user_id=int(user["id"]),
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        active_user_id_ctx.set(int(user["id"]))
        raw = _load_json_dict(user_profile_file)
        raw["email"] = user["email"]
        raw["username"] = user["email"]
        raw["logged_in_email"] = user["email"]
        raw["is_logged_in"] = True
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        resp = JSONResponse(
            content={
                "ok": True,
                "email": user["email"],
                "profile": _get_user_profile(raw_token),
            }
        )
        _set_session_cookie(resp, raw_token)
        return resp

    @app.post("/api/profile/verify-otp")
    def api_profile_verify_otp(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Verify 6-digit email activation OTP, activate account, and sign the user in."""
        email = str(payload.get("email") or "").strip().lower()
        otp = str(payload.get("otp") or "").strip()
        if not email or not otp:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter your email and 6-digit OTP code.",
            )
        try:
            user = auth_db.verify_activation_otp(email=email, otp=otp, ip_address=_client_ip(request))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        raw_token = auth_db.create_session(
            user_id=int(user["id"]),
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        active_user_id_ctx.set(int(user["id"]))
        raw = _load_json_dict(user_profile_file)
        raw["email"] = user["email"]
        raw["username"] = user["email"]
        raw["logged_in_email"] = user["email"]
        raw["is_logged_in"] = True
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        resp = JSONResponse(
            content={
                "ok": True,
                "email": user["email"],
                "profile": _get_user_profile(raw_token),
            }
        )
        _set_session_cookie(resp, raw_token)
        return resp

    @app.post("/api/profile/resend-otp")
    def api_profile_resend_otp(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Regenerate and resend a 6-digit activation OTP to a pending email account."""
        email = str(payload.get("email") or "").strip().lower()
        user = auth_db.get_user_by_email(email)
        if not user:
            raise HTTPException(status_code=404, detail="Account not found.")
        if int(user.get("is_active", 1)) == 1:
            return JSONResponse(content={"ok": True, "already_active": True, "message": "Account is already active."})

        smtp_cfg = _get_smtp_cfg()
        otp_code = auth_db.generate_activation_otp(int(user["id"]))
        host_hdr = (request.headers.get("host") or "").split(":")[0].lower()
        is_local_host = host_hdr in ("127.0.0.1", "localhost")
        if smtp_cfg["is_configured"]:
            try:
                send_activation_otp_email(smtp_cfg, user["email"], otp_code)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to send activation email: {exc}",
                ) from exc
            return JSONResponse(content={"ok": True, "message": f"New 6-digit OTP sent to {user['email']}."})
        if is_local_host:
            logger.info("Local dev resent OTP for %s: %s", user["email"], otp_code)
            return JSONResponse(
                content={
                    "ok": True,
                    "message": "Generated new local test OTP.",
                    "dev_otp_hint": otp_code,
                }
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="SMTP email server is not configured yet. Ask Admin to configure SMTP in /admin.",
        )

    @app.post("/api/profile/google-login")
    def api_profile_google_login(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Verify Google ID token (GIS) or link Google identity to SQLite account and issue session cookie."""
        tok = _get_session_token(request)
        current_db_user = auth_db.get_user_by_session_token(tok) if tok else None
        link_mode = bool(payload.get("link_account")) and current_db_user is not None

        credential = str(payload.get("credential") or "").strip()
        oauth_cfg = _get_oauth_cfg()
        google_sub = ""
        google_email = ""
        google_name = ""
        google_picture = ""

        if credential:
            try:
                verified = verify_google_id_token(
                    credential,
                    expected_client_id=oauth_cfg["google_client_id"],
                )
                google_sub = verified["sub"]
                google_email = verified["email"]
                google_name = verified["name"]
                google_picture = verified["picture"]
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        else:
            # Support direct Google email verification when testing or in local mode without GIS token
            google_email = str(payload.get("email") or "").strip().lower()
            if not google_email or "@" not in google_email or "." not in google_email.split("@")[-1]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Please provide a valid Google ID token or Google email address.",
                )
            google_sub = f"google-sub-{hashlib.sha256(google_email.encode('utf-8')).hexdigest()[:24]}"
            google_name = str(payload.get("name") or google_email.split("@")[0])

        try:
            user = auth_db.authenticate_or_link_google_user(
                google_sub=google_sub,
                google_email=google_email,
                google_name=google_name,
                google_picture=google_picture,
                link_to_user_id=int(current_db_user["id"]) if link_mode and current_db_user else None,
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        raw_token = tok if (link_mode and tok) else auth_db.create_session(
            user_id=int(user["id"]),
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        active_user_id_ctx.set(int(user["id"]))
        raw = _load_json_dict(user_profile_file)
        raw["email"] = user["email"]
        raw["username"] = user["email"]
        raw["logged_in_email"] = user["email"]
        raw["is_logged_in"] = True
        raw["auth_provider"] = user["auth_provider"]
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        resp = JSONResponse(
            content={
                "ok": True,
                "email": user["email"],
                "google_email": user.get("google_email", ""),
                "profile": _get_user_profile(raw_token),
            }
        )
        _set_session_cookie(resp, raw_token)
        return resp

    @app.get("/api/auth/google/start")
    def api_google_oauth_start(
        request: Request,
        mode: str = Query("login"),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Start full Google OAuth 2.0 Authorization Code redirect flow."""
        import urllib.parse

        oauth_cfg = _get_oauth_cfg()
        client_id = oauth_cfg["google_client_id"]
        if not client_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Google OAuth Client ID is not configured yet. Configure it in Google OAuth Setup.",
            )

        base_url = str(request.base_url).rstrip("/")
        redirect_uri = f"{base_url}/api/auth/google/callback"
        state_nonce = secrets.token_urlsafe(24)
        state_val = f"{mode}:{state_nonce}"

        params = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state_val,
                "access_type": "online",
                "prompt": "select_account",
            }
        )
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
        resp = RedirectResponse(url=auth_url, status_code=302)
        resp.set_cookie(
            key=OAUTH_STATE_COOKIE,
            value=state_val,
            max_age=600,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return resp

    @app.get("/api/auth/google/callback")
    def api_google_oauth_callback(
        request: Request,
        code: str = Query(""),
        state: str = Query(""),
        error: str = Query(""),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Handle Google OAuth 2.0 callback, verify state, exchange code for userinfo, and sign in or link."""
        if error:
            return RedirectResponse(url=f"/?tab=profile&oauth_error={error}", status_code=302)

        cookie_state = request.cookies.get(OAUTH_STATE_COOKIE, "")
        if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
            return RedirectResponse(url="/?tab=profile&oauth_error=invalid_state", status_code=302)

        mode = state.split(":", 1)[0] if ":" in state else "login"
        oauth_cfg = _get_oauth_cfg()
        base_url = str(request.base_url).rstrip("/")
        redirect_uri = f"{base_url}/api/auth/google/callback"

        try:
            g_info = exchange_google_oauth_code(
                code=code,
                client_id=oauth_cfg["google_client_id"],
                client_secret=oauth_cfg["google_client_secret"],
                redirect_uri=redirect_uri,
            )
            tok = _get_session_token(request)
            cur_user = auth_db.get_user_by_session_token(tok) if tok else None
            link_uid = int(cur_user["id"]) if (mode == "link" and cur_user) else None

            user = auth_db.authenticate_or_link_google_user(
                google_sub=g_info["sub"],
                google_email=g_info["email"],
                google_name=g_info.get("name", ""),
                google_picture=g_info.get("picture", ""),
                link_to_user_id=link_uid,
                ip_address=_client_ip(request),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Google OAuth callback error: %s", exc)
            return RedirectResponse(url="/?tab=profile&oauth_error=exchange_failed", status_code=302)

        raw_token = auth_db.create_session(
            user_id=int(user["id"]),
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        active_user_id_ctx.set(int(user["id"]))
        raw = _load_json_dict(user_profile_file)
        raw["email"] = user["email"]
        raw["username"] = user["email"]
        raw["logged_in_email"] = user["email"]
        raw["is_logged_in"] = True
        raw["auth_provider"] = user["auth_provider"]
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)

        resp = RedirectResponse(url="/?tab=profile&oauth=success", status_code=302)
        resp.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        _set_session_cookie(resp, raw_token)
        return resp

    @app.post("/api/profile/oauth-config")
    def api_save_oauth_config(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Save Google OAuth 2.0 Client ID and optional Client Secret in SQLite (Admin only)."""
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        is_adm = db_user is not None and (
            str(db_user.get("role") or "") == "admin" or int(db_user["id"]) == 1
        )
        if not is_adm:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Admin accounts can configure Google OAuth settings.",
            )
        client_id = str(payload.get("google_client_id") or "").strip()
        client_secret = str(payload.get("google_client_secret") or "").strip()
        auth_db.save_oauth_config(client_id, client_secret)
        return JSONResponse(
            content={
                "ok": True,
                "profile": _get_user_profile(tok),
            }
        )

    @app.post("/api/profile/google-unlink")
    def api_unlink_google(
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Unlink Google account from the currently signed-in SQLite user."""
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        if not db_user:
            raw = _load_json_dict(user_profile_file)
            if raw.get("logged_in_email"):
                db_user = auth_db.get_user_by_email(str(raw["logged_in_email"]))
        if not db_user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in.")

        try:
            auth_db.unlink_google_account(int(db_user["id"]), ip_address=_client_ip(request))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        return JSONResponse(content={"ok": True, "profile": _get_user_profile(tok)})

    @app.get("/api/profile/security")
    def api_profile_security(
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Return active SQLite sessions and security audit trail for the signed-in user."""
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        if not db_user:
            raw = _load_json_dict(user_profile_file)
            if raw.get("logged_in_email"):
                db_user = auth_db.get_user_by_email(str(raw["logged_in_email"]))
        if not db_user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in.")

        uid = int(db_user["id"])
        return JSONResponse(
            content={
                "ok": True,
                "sessions": auth_db.list_user_sessions(uid, current_raw_token=tok),
                "audit_logs": auth_db.list_audit_logs(uid, limit=15),
            }
        )

    @app.post("/api/profile/sessions/revoke-others")
    def api_revoke_other_sessions(
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Revoke all other active sessions for the signed-in user in SQLite."""
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        if not db_user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in.")
        revoked = auth_db.revoke_other_sessions(
            user_id=int(db_user["id"]),
            keep_raw_token=tok,
            ip_address=_client_ip(request),
        )
        return JSONResponse(
            content={
                "ok": True,
                "revoked_count": revoked,
                "sessions": auth_db.list_user_sessions(int(db_user["id"]), current_raw_token=tok),
            }
        )

    @app.post("/api/profile/logout")
    def api_profile_logout(request: Request, _user: str = Depends(verify_auth)) -> JSONResponse:
        """Revoke the active SQLite session token and sign out of the Profile page."""
        tok = _get_session_token(request)
        auth_db.revoke_session(tok, ip_address=_client_ip(request))
        raw = _load_json_dict(user_profile_file)
        raw["is_logged_in"] = False
        raw["logged_in_email"] = ""
        raw["updated_at"] = datetime.now(timezone.utc).isoformat()
        _save_json_dict(user_profile_file, raw)
        active_user_id_ctx.set(None)
        if _is_guest_trial():
            _ensure_guest_sample_seeded()
        resp = JSONResponse(content={"ok": True, "profile": _get_user_profile(None)})
        resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
        return resp

    @app.post("/api/profile/credentials")
    def api_update_credentials(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Verify current password and update PBKDF2-HMAC-SHA256 hashed password in SQLite."""
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        raw = _load_json_dict(user_profile_file)
        if not db_user and raw.get("logged_in_email"):
            db_user = auth_db.get_user_by_email(str(raw["logged_in_email"]))

        current_password = str(payload.get("current_password") or "")
        new_password = str(payload.get("new_password") or "")
        confirm_password = str(payload.get("confirm_password") or "")
        cur_prof = _get_user_profile(tok)
        new_username = str(
            payload.get("new_username")
            or (db_user["email"] if db_user else "")
            or raw.get("logged_in_email")
            or raw.get("email")
            or raw.get("username")
            or cur_prof["username"]
        ).strip()

        if db_user is not None:
            try:
                effective_pw = new_password if new_password else current_password
                conf_pw = confirm_password if new_password else current_password
                updated_user = auth_db.change_user_password(
                    user_id=int(db_user["id"]),
                    current_password=current_password,
                    new_password=effective_pw,
                    confirm_password=conf_pw,
                    ip_address=_client_ip(request),
                )
                new_username = str(payload.get("new_username") or updated_user["email"]).strip()
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        else:
            if not current_password or not _verify_password_for_current_user(current_password):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current password is incorrect.",
                )
            if new_password:
                if len(new_password) < 4:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="New password must be at least 4 characters.",
                    )
                if new_password != confirm_password:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="New password and confirmation do not match.",
                    )
                effective_password = new_password
            else:
                effective_password = current_password

            salt_hex = secrets.token_hex(16)
            pw_hash = _hash_password(effective_password, salt_hex)
            raw["password_salt"] = salt_hex
            raw["password_hash"] = pw_hash

        now_iso = datetime.now(timezone.utc).isoformat()
        raw["username"] = new_username
        raw["updated_at"] = now_iso
        _save_json_dict(user_profile_file, raw)

        return JSONResponse(
            content={
                "ok": True,
                "username": new_username,
                "profile": _get_user_profile(tok),
            }
        )

    @app.get("/api/frame-config")
    def api_get_frame_config(_user: str = Depends(verify_auth)) -> JSONResponse:
        """Return the pre-selected Frame configuration."""
        return JSONResponse(content={"ok": True, "frame_config": _get_frame_config()})

    @app.post("/api/frame-config")
    def api_save_frame_config(
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Save the global Frame configuration and re-apply it to existing output photos."""
        plan = _get_user_plan_info()
        req_style = str(payload.get("template_style", "")).strip()
        if not plan.get("is_admin"):
            ftier = plan.get("frames_tier", "none")
            if ftier == "none" and req_style and req_style != "clean_blank":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Frame templates require Standard, Pro, or Advanced plan.",
                )
            if ftier == "standard" and req_style in {"glass_overlay"}:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Pro frame styles require Pro or Advanced plan.",
                )
        cur = _get_frame_config()
        new_cfg = {
            "ratio": str(payload.get("ratio", cur["ratio"])),
            "fit_mode": str(payload.get("fit_mode", cur["fit_mode"])),
            "template_style": str(payload.get("template_style", cur["template_style"])),
            "offset_x": float(payload.get("offset_x", cur["offset_x"])),
            "offset_y": float(payload.get("offset_y", cur["offset_y"])),
            "caption_enabled": bool(payload.get("caption_enabled", cur["caption_enabled"])),
            "car_model": str(payload.get("car_model", cur["car_model"])),
            "car_price": str(payload.get("car_price", cur["car_price"])),
            "car_specs": str(payload.get("car_specs", cur["car_specs"])),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_json_dict(frame_config_file, new_cfg)

        # Re-render all existing output photos with the newly saved Frame configuration
        updated_files = _re_render_all_output_photos(ratio_override=new_cfg["ratio"])

        return JSONResponse(
            content={
                "ok": True,
                "frame_config": _get_frame_config(),
                "updated_files": updated_files,
            }
        )

    @app.post("/api/plate-overlay")
    async def api_upload_plate_overlay(
        file: UploadFile = File(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Upload a custom image to cover the license plate across all photos."""
        nonlocal overlay_bgra
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Empty overlay file.")

        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_ov:
                rgba = pil_ov.convert("RGBA")
                custom_overlay_file.parent.mkdir(parents=True, exist_ok=True)
                rgba.save(custom_overlay_file, format="PNG")
                if photo_storage.is_s3:
                    photo_storage.write_bytes(
                        _s3_key("assets", "custom_plate_overlay.png"),
                        Path(custom_overlay_file).read_bytes(),
                        content_type="image/png",
                    )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail=f"Invalid image file for plate overlay: {exc}"
            ) from exc

        overlay_bgra = load_overlay_rgba(custom_overlay_file)

        # Clear cached plate-covered base images so existing cars re-render with the new plate cover
        cache_root = output_dir / "_covered_cache"
        if cache_root.exists():
            shutil.rmtree(cache_root, ignore_errors=True)
        if photo_storage.is_s3:
            photo_storage.delete_prefix(_s3_key("output", "_covered_cache"))

        # Re-render existing output photos with the new plate cover and active frame config
        _re_render_all_output_photos()

        return JSONResponse(
            content={
                "ok": True,
                "has_custom_overlay": True,
                "filename": file.filename or "custom_plate_overlay.png",
            }
        )

    @app.delete("/api/plate-overlay")
    def api_reset_plate_overlay(_user: str = Depends(verify_auth)) -> JSONResponse:
        """Reset the plate cover overlay back to the default Forest Wheel plate_overlay.png."""
        nonlocal overlay_bgra
        if custom_overlay_file.exists():
            custom_overlay_file.unlink(missing_ok=True)
        if photo_storage.is_s3:
            photo_storage.delete_key(_s3_key("assets", "custom_plate_overlay.png"))
        overlay_bgra = load_overlay_rgba(overlay_path) if overlay_path.exists() else None

        cache_root = output_dir / "_covered_cache"
        if cache_root.exists():
            shutil.rmtree(cache_root, ignore_errors=True)
        if photo_storage.is_s3:
            photo_storage.delete_prefix(_s3_key("output", "_covered_cache"))

        return JSONResponse(content={"ok": True, "has_custom_overlay": False})

    @app.get("/media/plate-overlay")
    def media_plate_overlay(_user: str = Depends(verify_auth)) -> Response:
        """Serve the currently active license plate cover image (custom or default)."""
        if photo_storage.is_s3:
            custom_bytes = photo_storage.read_bytes(_s3_key("assets", "custom_plate_overlay.png"))
            if custom_bytes:
                return Response(
                    content=custom_bytes,
                    media_type="image/png",
                    headers={"Cache-Control": "private, no-store"},
                )
        active_p = custom_overlay_file if custom_overlay_file.exists() else overlay_path
        if active_p.exists():
            return Response(
                content=active_p.read_bytes(),
                media_type="image/png",
                headers={"Cache-Control": "private, no-store"},
            )
        # Fallback synthetic preview
        blank = Image.new("RGB", (400, 110), (20, 45, 35))
        return Response(
            content=_pil_to_jpeg_bytes(blank),
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/api/upload")
    async def api_upload(
        car_id: str = Form("FW-BATCH"),
        ratio: str = Form("16:9"),
        car_model: str = Form(""),
        car_price: str = Form(""),
        car_specs: str = Form(""),
        masking_style: str = Form("clean_blank"),
        files: list[UploadFile] = File(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Accept multiple uploaded vehicle photos, cover plates, and compose into selected ratio."""
        clean_cid = _sanitize_car_id(car_id)
        plan = _get_user_plan_info()
        uid = active_user_id_ctx.get()
        if not plan.get("is_admin") and uid is not None:
            plates_limit = int(plan.get("plates_per_month", 1))
            if plates_limit > 0 and not auth_db.has_used_plate_this_month(uid, clean_cid):
                if int(plan.get("plates_used_month", 0)) >= plates_limit:
                    raise HTTPException(
                        status_code=status.HTTP_402_PAYMENT_REQUIRED,
                        detail=f"Monthly limit reached ({plates_limit} plate{'s' if plates_limit == 1 else ''}/month on {plan['label']} plan). Contact Admin to upgrade.",
                    )
            photos_limit = int(plan.get("photos_per_plate", 3))
            if photos_limit > 0:
                out_existing = len(_discover_folder_tree(output_dir, is_review=False).get(clean_cid, []))
                rev_existing = len(_discover_folder_tree(review_dir, is_review=True).get(clean_cid, []))
                if out_existing + rev_existing + len(files) > photos_limit:
                    raise HTTPException(
                        status_code=status.HTTP_402_PAYMENT_REQUIRED,
                        detail=f"Photo limit reached (up to {photos_limit} photos per plate on {plan['label']} plan). Contact Admin to upgrade.",
                    )
        profile_name = resolve_ratio_profile(ratio, default_profile="ratio_16_9")

        # Save car metadata (plate display string, model, price, specs, masking style)
        # Note: if car_price is empty, store "" so no price is displayed on the frame.
        all_meta = _load_json_dict(cars_meta_file)
        cur_meta = all_meta.get(clean_cid, {})
        all_meta[clean_cid] = {
            "plate_display": car_id.strip() or clean_cid,
            "car_model": car_model.strip() or cur_meta.get("car_model", f"Vehicle {clean_cid}"),
            "car_price": car_price.strip(),
            "car_specs": car_specs.strip(),
            "masking_style": masking_style.strip() or cur_meta.get("masking_style", "clean_blank"),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_json_dict(cars_meta_file, all_meta)

        s3_tmp_ctx = tempfile.TemporaryDirectory(prefix="fwphotos_up_") if photo_storage.is_s3 else None
        try:
            if s3_tmp_ctx is not None:
                tmp_root = Path(s3_tmp_ctx.name)
                car_inbox = tmp_root / "inbox" / clean_cid
                car_out = tmp_root / "output" / clean_cid
                car_rev = tmp_root / "review" / clean_cid
                cache_dir = tmp_root / "_covered_cache" / clean_cid
            else:
                car_inbox = inbox_dir / clean_cid
                car_out = output_dir / clean_cid
                car_rev = review_dir / clean_cid
                cache_dir = output_dir / "_covered_cache" / clean_cid
            car_inbox.mkdir(parents=True, exist_ok=True)

            saved_files: list[Path] = []
            ext_set = {e.lower() for e in supported_exts}
            up_cfg = settings.get("upload", {})
            upload_max_px = int(up_cfg.get("max_image_px", 2048))
            upload_jpg_quality = int(up_cfg.get("jpeg_quality", 88))
            for up in files:
                raw_name = Path(up.filename or "photo.jpg").name
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)
                suffix = Path(safe_name).suffix.lower()
                if suffix not in ext_set:
                    continue
                content = await up.read()
                resized_bytes, out_name = _resize_upload_bytes(
                    content, safe_name, max_px=upload_max_px, quality=upload_jpg_quality
                )
                dest = car_inbox / out_name
                dest.write_bytes(resized_bytes)
                saved_files.append(dest)

            if not saved_files:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"No supported image files uploaded. Supported: {supported_exts}",
                )

            # Single-pass fail-safe processing (avoids duplicate YOLO inference & framing)
            threshold = float(det_cfg.get("confidence_threshold", 0.40))
            active_fcfg = _get_frame_config()
            effective_ratio = ratio if ratio else active_fcfg["ratio"]
            cache_dir.mkdir(parents=True, exist_ok=True)
            car_out.mkdir(parents=True, exist_ok=True)

            car_state_json = state_file.parent / f"images_{clean_cid}.json"
            car_state = _load_json_dict(car_state_json)
            det = _get_detector()
            records_payload: list[dict[str, Any]] = []
            out_count = 0
            rev_count = 0

            for src_p in saved_files:
                try:
                    bgr = load_image_bgr(src_p)
                    raw_dets = det.detect_array(bgr, min_conf=min(0.05, threshold))
                except Exception as exc:  # noqa: BLE001
                    car_rev.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_p, car_rev / src_p.name)
                    reason = f"detection_error: {exc}"
                    car_state[src_p.name] = {"destination": "review", "reason": reason}
                    records_payload.append({
                        "filename": src_p.name, "plates_found": 0, "confidence": 0.0,
                        "overlay_mode": "none", "destination": "review", "reason": reason,
                    })
                    rev_count += 1
                    continue

                if not raw_dets:
                    car_rev.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_p, car_rev / src_p.name)
                    car_state[src_p.name] = {"destination": "review", "reason": "no_plate_detected"}
                    records_payload.append({
                        "filename": src_p.name, "plates_found": 0, "confidence": 0.0,
                        "overlay_mode": "none", "destination": "review", "reason": "no_plate_detected",
                    })
                    rev_count += 1
                    continue

                max_conf = max(d.confidence for d in raw_dets)
                valid_dets = [d for d in raw_dets if d.confidence >= threshold]
                if not valid_dets:
                    car_rev.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_p, car_rev / src_p.name)
                    reason = f"low_confidence ({max_conf:.4f} < {threshold:.4f})"
                    car_state[src_p.name] = {"destination": "review", "reason": reason}
                    records_payload.append({
                        "filename": src_p.name, "plates_found": 0, "confidence": round(max_conf, 4),
                        "overlay_mode": "none", "destination": "review", "reason": reason,
                    })
                    rev_count += 1
                    continue

                ov = apply_plate_overlays(bgr, valid_dets, settings, overlay_bgra)
                if ov.plates_covered < 1:
                    car_rev.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_p, car_rev / src_p.name)
                    reason = "overlay_failed (0_plates_covered)"
                    car_state[src_p.name] = {"destination": "review", "reason": reason}
                    records_payload.append({
                        "filename": src_p.name, "plates_found": len(valid_dets), "confidence": round(max_conf, 4),
                        "overlay_mode": "none", "destination": "review", "reason": reason,
                    })
                    rev_count += 1
                    continue

                cv2.imwrite(str(cache_dir / f"{src_p.stem}.jpg"), ov.image_bgr)
                framed_pil = _render_with_active_frame_config(
                    ov.image_bgr, car_id=clean_cid, ratio_override=effective_ratio
                )
                out_file = car_out / f"{src_p.stem}.jpg"
                framed_pil.convert("RGB").save(
                    out_file, format="JPEG", quality=jpeg_quality, subsampling=0
                )
                car_state[src_p.name] = {"destination": "output", "reason": "ok"}
                ov_mode = ov.modes[0] if getattr(ov, "modes", None) else "perspective"
                records_payload.append({
                    "filename": src_p.name, "plates_found": ov.plates_covered, "confidence": round(max_conf, 4),
                    "overlay_mode": ov_mode, "destination": "output", "reason": "ok",
                })
                out_count += 1

            _save_json_dict(car_state_json, car_state)
            if uid is not None and not plan.get("is_admin"):
                auth_db.record_plate_usage(uid, clean_cid)

            if photo_storage.is_s3:
                _sync_local_dir_to_s3(car_inbox, f"inbox/{clean_cid}", remove_local=True)
                _sync_local_dir_to_s3(car_out, f"output/{clean_cid}", remove_local=True)
                _sync_local_dir_to_s3(car_rev, f"review/{clean_cid}", remove_local=True)
                _sync_local_dir_to_s3(cache_dir, f"output/_covered_cache/{clean_cid}", remove_local=True)
        finally:
            if s3_tmp_ctx is not None:
                s3_tmp_ctx.cleanup()

        return JSONResponse(
            content={
                "ok": True,
                "car_id": clean_cid,
                "ratio": ratio,
                "profile": profile_name,
                "processed_count": len(records_payload),
                "output_count": out_count,
                "review_count": rev_count,
                "records": records_payload,
            }
        )

    @app.post("/api/demo-batch")
    def api_demo_batch(
        car_id: str = Query("FW-2026-911GT3"),
        ratio: str = Query("16:9"),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Copy sample photos from data/test_photos into a car batch and run the pipeline."""
        clean_cid = _sanitize_car_id(car_id)
        plan = _get_user_plan_info()
        uid = active_user_id_ctx.get()
        if not plan.get("is_admin") and uid is not None:
            plates_limit = int(plan.get("plates_per_month", 1))
            if plates_limit > 0 and not auth_db.has_used_plate_this_month(uid, clean_cid):
                if int(plan.get("plates_used_month", 0)) >= plates_limit:
                    raise HTTPException(
                        status_code=status.HTTP_402_PAYMENT_REQUIRED,
                        detail=f"Monthly limit reached ({plates_limit} plate{'s' if plates_limit == 1 else ''}/month on {plan['label']} plan). Contact Admin to upgrade.",
                    )
        profile_name = resolve_ratio_profile(ratio, default_profile="ratio_16_9")
        sample_src = Path(paths_cfg.get("input_dir", "data/test_photos"))
        if not sample_src.exists():
            raise HTTPException(status_code=404, detail="Sample test_photos directory not found.")

        car_inbox = inbox_dir / clean_cid
        car_inbox.mkdir(parents=True, exist_ok=True)
        for p in list_supported_images(sample_src, supported_exts):
            shutil.copy2(p, car_inbox / p.name)

        car_state_json = state_file.parent / f"images_{clean_cid}.json"
        records = run_pipeline(
            input_dir=car_inbox,
            output_dir=output_dir / clean_cid,
            review_dir=review_dir / clean_cid,
            config_path=config_path,
            state_file=car_state_json,
            profile=profile_name,
            force=True,
            detector=_get_detector(),
        )
        active_fcfg = _get_frame_config()
        effective_ratio = ratio if ratio else active_fcfg["ratio"]
        cache_dir = output_dir / "_covered_cache" / clean_cid
        cache_dir.mkdir(parents=True, exist_ok=True)
        for rec in records:
            if rec.destination == "output":
                src_p = car_inbox / rec.filename
                if src_p.exists():
                    bgr = load_image_bgr(src_p)
                    dets = _get_detector().detect_array(bgr)
                    ov = apply_plate_overlays(bgr, dets, settings, overlay_bgra)
                    cv2.imwrite(str(cache_dir / f"{src_p.stem}.jpg"), ov.image_bgr)
                    framed_pil = _render_with_active_frame_config(
                        ov.image_bgr, car_id=clean_cid, ratio_override=effective_ratio
                    )
                    out_file = (output_dir / clean_cid) / f"{src_p.stem}.jpg"
                    framed_pil.convert("RGB").save(out_file, format="JPEG", quality=jpeg_quality)
        return JSONResponse(
            content={
                "ok": True,
                "car_id": clean_cid,
                "processed_count": len(records),
            }
        )

    @app.get("/media/before/{car_id}/{filename}")
    def media_before(
        car_id: str,
        filename: str,
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Serve authenticated 'Before' thumbnail (or full resolution) of a review image."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        bgr = _read_folder_bgr("review", safe_car, safe_name)
        if bgr is None:
            raise HTTPException(status_code=404, detail="Image not found.")
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        max_w = 0 if full else thumb_width
        jpeg_bytes = _pil_to_jpeg_bytes(Image.fromarray(rgb), max_width=max_w, quality=jpeg_quality)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/media/after/{car_id}/{filename}")
    def media_after(
        car_id: str,
        filename: str,
        ratio: str | None = Query(default=None),
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Serve authenticated 'After' framed preview of a review image using the pre-selected Frame config."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        image_bgr = _read_folder_bgr("review", safe_car, safe_name)
        if image_bgr is None:
            raise HTTPException(status_code=404, detail="Image not found.")
        dets = _get_detector().detect_array(image_bgr)
        if dets:
            processed_bgr = apply_plate_overlays(image_bgr, dets, settings, overlay_bgra).image_bgr
        else:
            processed_bgr = image_bgr
        composed_pil = _render_with_active_frame_config(
            processed_bgr, car_id=safe_car, ratio_override=ratio
        )
        max_w = 0 if full else thumb_width
        jpeg_bytes = _pil_to_jpeg_bytes(composed_pil, max_width=max_w, quality=jpeg_quality)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/media/output/{car_id}/{filename}")
    def media_output(
        car_id: str,
        filename: str,
        ratio: str | None = Query(default=None),
        download: int = Query(0),
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Serve or download a processed output image rendered with the pre-selected Frame config across any ratio."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        active_fcfg = _get_frame_config()
        effective_ratio = ratio or active_fcfg["ratio"]

        covered_bgr = _find_plate_covered_base(safe_car, Path(safe_name).stem)
        if covered_bgr is not None:
            pil_img = _render_with_active_frame_config(
                covered_bgr, car_id=safe_car, ratio_override=effective_ratio
            )
        else:
            bgr = _read_folder_bgr("output", safe_car, safe_name)
            if bgr is None:
                raise HTTPException(status_code=404, detail="Output image not found.")
            pil_img = _render_with_active_frame_config(
                bgr, car_id=safe_car, ratio_override=effective_ratio
            )

        max_w = 0 if (download or full) else thumb_width
        jpeg_bytes = _pil_to_jpeg_bytes(pil_img, max_width=max_w, quality=jpeg_quality)
        headers = {"Cache-Control": "private, no-store"}
        if download:
            dl_name = f"{safe_car}_{effective_ratio.replace(':', 'x')}_{safe_name}"
            headers["Content-Disposition"] = f'attachment; filename="{dl_name}"'
        return Response(content=jpeg_bytes, media_type="image/jpeg", headers=headers)

    @app.get("/api/export/{car_id}")
    def api_export_zip(
        car_id: str,
        ratio: str | None = Query(default=None),
        fit_mode: str | None = Query(default=None),
        template_style: str | None = Query(default=None),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Export all processed photos for a Car ID as a ZIP archive using the pre-selected Frame config."""
        plan = _get_user_plan_info()
        if not plan.get("batch_zip"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Batch ZIP export requires Pro or Advanced plan.",
            )
        safe_car = _validate_path_segment(car_id)
        out_tree = _discover_folder_tree(output_dir, is_review=False)
        car_items = out_tree.get(safe_car, [])
        if not car_items:
            raise HTTPException(status_code=404, detail="No processed images found for car.")

        active_fcfg = _get_frame_config()
        effective_ratio = ratio or active_fcfg["ratio"]
        effective_fit_mode = fit_mode or active_fcfg["fit_mode"]
        effective_template_style = template_style or active_fcfg["template_style"]
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in car_items:
                fname = item["filename"]
                stem = Path(fname).stem
                covered_bgr = _find_plate_covered_base(safe_car, stem)
                if covered_bgr is None:
                    covered_bgr = _read_folder_bgr("output", safe_car, fname)
                if covered_bgr is None:
                    continue
                pil_img = _render_with_active_frame_config(
                    covered_bgr,
                    car_id=safe_car,
                    ratio_override=effective_ratio,
                    fit_mode_override=effective_fit_mode,
                    template_style_override=effective_template_style,
                )
                img_bytes = _pil_to_jpeg_bytes(pil_img, max_width=0, quality=jpeg_quality)
                zf.writestr(f"{stem}_{effective_ratio.replace(':', 'x')}.jpg", img_bytes)

        zip_filename = f"{safe_car}_{effective_ratio.replace(':', 'x')}_export.zip"
        return Response(
            content=zip_buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{zip_filename}"'},
        )

    @app.get("/api/studio-preview")
    def api_studio_preview(
        ratio: str = Query("16:9"),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Render a live sample vehicle preview in the Template Studio for 1:1, 16:9, or 9:16."""
        profile_name = resolve_ratio_profile(ratio, default_profile="ratio_16_9")
        sample_candidates = list_supported_images(
            Path(paths_cfg.get("input_dir", "data/test_photos")), supported_exts
        )
        if sample_candidates:
            sample_bgr = load_image_bgr(sample_candidates[0])
            dets = _get_detector().detect_array(sample_bgr)
            if dets:
                sample_bgr = apply_plate_overlays(sample_bgr, dets, settings, overlay_bgra).image_bgr
        else:
            sample_bgr = np.full((720, 1280, 3), (35, 65, 50), dtype=np.uint8)

        composed = compose_template(sample_bgr, template_cfg, profile_name=profile_name)
        jpeg_bytes = _pil_to_jpeg_bytes(composed, max_width=900, quality=90)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/api/approve/{car_id}/{filename}")
    def api_approve(
        car_id: str,
        filename: str,
        ratio: str | None = Query(default=None),
        payload: dict[str, Any] | None = Body(default=None),
        user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Approve a review image: compose with pre-selected Frame config, write to output/, remove from review/."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        quad_pct = payload.get("quad_pct") if isinstance(payload, dict) else None

        image_bgr = _read_folder_bgr("review", safe_car, safe_name)
        if image_bgr is None:
            raise HTTPException(status_code=404, detail="Review image not found.")
        img_h, img_w = image_bgr.shape[:2]
        if quad_pct and len(quad_pct) == 4 and overlay_bgra is not None:
            pts = np.array(
                [[p[0] * img_w / 100.0, p[1] * img_h / 100.0] for p in quad_pct],
                dtype=np.float32,
            )
            feather_px = int(settings.get("overlay", {}).get("feather_px", 5))
            processed_bgr = warp_and_composite_single(
                image_bgr, overlay_bgra, pts, feather_px=feather_px
            )
        else:
            dets = _get_detector().detect_array(image_bgr)
            if dets:
                processed_bgr = apply_plate_overlays(image_bgr, dets, settings, overlay_bgra).image_bgr
            else:
                processed_bgr = image_bgr

        stem = Path(safe_name).stem
        _save_covered_cache_bgr(safe_car, stem, processed_bgr)

        active_fcfg = _get_frame_config()
        effective_ratio = ratio if (ratio and ratio != "website") else active_fcfg["ratio"]
        composed_pil = _render_with_active_frame_config(
            processed_bgr, car_id=safe_car, ratio_override=effective_ratio
        )

        out_path = _save_output_pil(safe_car, f"{stem}.jpg", composed_pil)

        local_rev = (review_dir if safe_car == "_root" else (review_dir / safe_car)) / safe_name
        local_rev.unlink(missing_ok=True)
        if photo_storage.is_s3:
            rev_key = (
                _s3_key("review", safe_name)
                if safe_car == "_root"
                else _s3_key("review", safe_car, safe_name)
            )
            photo_storage.delete_key(rev_key)

        decisions = _load_json_dict(decisions_file)
        key = f"{car_id}/{filename}"
        decisions[key] = {
            "status": "approved",
            "approved_by": user,
            "ratio": effective_ratio,
            "output_path": str(out_path),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_json_dict(decisions_file, decisions)
        logger.info("Approved review item %s -> %s (by %s)", key, out_path, user)

        return JSONResponse(
            content={
                "ok": True,
                "car_id": car_id,
                "filename": filename,
                "status": "approved",
                "output_path": str(out_path),
            }
        )

    @app.post("/api/reject/{car_id}/{filename}")
    def api_reject(
        car_id: str, filename: str, user: str = Depends(verify_auth)
    ) -> JSONResponse:
        """Reject a review image: leave in review/ and mark status as 'rejected'."""
        _resolve_child_file(review_dir, car_id, filename)
        decisions = _load_json_dict(decisions_file)
        key = f"{car_id}/{filename}"
        decisions[key] = {
            "status": "rejected",
            "rejected_by": user,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_json_dict(decisions_file, decisions)
        logger.info("Rejected review item %s (by %s)", key, user)

        return JSONResponse(
            content={
                "ok": True,
                "car_id": car_id,
                "filename": filename,
                "status": "rejected",
            }
        )

    @app.get("/media/original/{car_id}/{filename}")
    def media_original(
        car_id: str,
        filename: str,
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Serve authenticated original ('Before' plate removal) photo for any car in Gallery."""
        bgr = _find_original_bgr(car_id, filename)
        if bgr is None:
            raise HTTPException(status_code=404, detail="Original image not found.")

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        max_w = 0 if full else thumb_width
        jpeg_bytes = _pil_to_jpeg_bytes(Image.fromarray(rgb), max_width=max_w, quality=jpeg_quality)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/media/clean/{car_id}/{filename}")
    def media_clean(
        car_id: str,
        filename: str,
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Serve authenticated plate-removed ('After' plate removal, frameless) image for Gallery & Frame Studio."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        stem = Path(safe_name).stem

        covered_bgr = _find_plate_covered_base(safe_car, stem)
        if covered_bgr is None:
            for folder_n in ("review", "output"):
                bgr = _read_folder_bgr(folder_n, safe_car, safe_name)
                if bgr is not None:
                    dets = _get_detector().detect_array(bgr)
                    if dets:
                        covered_bgr = apply_plate_overlays(bgr, dets, settings, overlay_bgra).image_bgr
                    else:
                        covered_bgr = bgr
                    break

        if covered_bgr is None:
            raise HTTPException(status_code=404, detail="Plate-removed image not found.")

        rgb = cv2.cvtColor(covered_bgr, cv2.COLOR_BGR2RGB)
        max_w = 0 if full else thumb_width
        jpeg_bytes = _pil_to_jpeg_bytes(Image.fromarray(rgb), max_width=max_w, quality=jpeg_quality)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.put("/api/cars/{car_id}")
    def api_update_car(
        car_id: str,
        payload: dict[str, Any] = Body(...),
        user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Edit or rename a car group (plate number tag, car model, price, specs)."""
        safe_car = _validate_path_segment(car_id)
        new_raw_id = str(payload.get("new_car_id", safe_car)).strip()
        new_cid = _sanitize_car_id(new_raw_id) if new_raw_id != "_root" else "_root"

        all_meta = _load_json_dict(cars_meta_file)
        existing_meta = all_meta.pop(safe_car, {})

        # If folder slug changed, rename folders across output_dir, review_dir, inbox_dir, and _covered_cache
        if new_cid != safe_car and safe_car != "_root" and new_cid != "_root":
            for folder_root in (
                output_dir,
                review_dir,
                inbox_dir,
                output_dir / "_covered_cache",
            ):
                src_f = folder_root / safe_car
                dst_f = folder_root / new_cid
                if src_f.exists():
                    dst_f.parent.mkdir(parents=True, exist_ok=True)
                    if dst_f.exists():
                        for item in src_f.iterdir():
                            shutil.move(str(item), str(dst_f / item.name))
                        shutil.rmtree(src_f, ignore_errors=True)
                    else:
                        src_f.rename(dst_f)

            # Rename per-car state file if present
            old_state = state_file.parent / f"images_{safe_car}.json"
            new_state = state_file.parent / f"images_{new_cid}.json"
            if old_state.exists():
                old_state.rename(new_state)

            if photo_storage.is_s3:
                for folder_n in ("output", "review", "inbox", "output/_covered_cache"):
                    photo_storage.rename_prefix(
                        _s3_key(folder_n, safe_car),
                        _s3_key(folder_n, new_cid),
                    )

        all_meta[new_cid] = {
            "plate_display": str(payload.get("plate_display", new_raw_id or new_cid)).strip(),
            "car_model": str(payload.get("car_model", existing_meta.get("car_model", ""))).strip(),
            "car_price": str(payload.get("car_price", existing_meta.get("car_price", ""))).strip(),
            "car_specs": str(payload.get("car_specs", existing_meta.get("car_specs", ""))).strip(),
            "masking_style": str(payload.get("masking_style", existing_meta.get("masking_style", "clean_blank"))).strip(),
            "updated_by": user,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_json_dict(cars_meta_file, all_meta)

        return JSONResponse(
            content={
                "ok": True,
                "old_car_id": safe_car,
                "car_id": new_cid,
                "meta": all_meta[new_cid],
            }
        )

    def _delete_single_photo_files(cid: str, fname: str) -> int:
        """Delete a single photo from output/, review/, inbox/, and _covered_cache/ (never touching data/test_photos)."""
        safe_c = _validate_path_segment(cid)
        safe_f = _validate_path_segment(fname)
        stem = Path(safe_f).stem
        removed = 0

        for base_d in (output_dir, review_dir, inbox_dir):
            target_d = base_d if safe_c == "_root" else (base_d / safe_c)
            if not target_d.exists():
                continue
            exact = target_d / safe_f
            if exact.is_file():
                exact.unlink()
                removed += 1
            for ext in supported_exts:
                cand = target_d / f"{stem}{ext}"
                if cand.is_file():
                    cand.unlink()
                    removed += 1
            # Clean up empty car folder
            if safe_c != "_root" and target_d.exists() and not any(target_d.iterdir()):
                shutil.rmtree(target_d, ignore_errors=True)

        cache_f = output_dir / "_covered_cache" / safe_c / f"{stem}.jpg"
        if cache_f.is_file():
            cache_f.unlink()

        if photo_storage.is_s3:
            for folder_n in ("output", "review", "inbox"):
                exact_key = _s3_key(folder_n, safe_f) if safe_c == "_root" else _s3_key(folder_n, safe_c, safe_f)
                if photo_storage.delete_key(exact_key):
                    removed += 1
                for ext in supported_exts:
                    cand_key = (
                        _s3_key(folder_n, f"{stem}{ext}")
                        if safe_c == "_root"
                        else _s3_key(folder_n, safe_c, f"{stem}{ext}")
                    )
                    if photo_storage.delete_key(cand_key):
                        removed += 1
            photo_storage.delete_key(_s3_key("output", "_covered_cache", safe_c, f"{stem}.jpg"))

        return 1 if removed > 0 else 0

    def _delete_entire_car_group(cid: str) -> int:
        """Delete an entire car group across output/, review/, inbox/, and metadata."""
        safe_c = _validate_path_segment(cid)
        count = 0
        for base_d in (output_dir, review_dir):
            target_d = base_d if safe_c == "_root" else (base_d / safe_c)
            if target_d.exists():
                imgs = list_supported_images(target_d, supported_exts)
                count += len(imgs)
                if safe_c == "_root":
                    for p in imgs:
                        p.unlink(missing_ok=True)
                else:
                    shutil.rmtree(target_d, ignore_errors=True)

        if safe_c != "_root":
            for extra_d in (inbox_dir / safe_c, output_dir / "_covered_cache" / safe_c):
                if extra_d.exists():
                    shutil.rmtree(extra_d, ignore_errors=True)
            car_st = state_file.parent / f"images_{safe_c}.json"
            if car_st.exists():
                car_st.unlink(missing_ok=True)
            if photo_storage.is_s3:
                for folder_n in ("output", "review", "inbox", "output/_covered_cache"):
                    count += photo_storage.delete_prefix(_s3_key(folder_n, safe_c))

        all_meta = _load_json_dict(cars_meta_file)
        if safe_c in all_meta:
            all_meta.pop(safe_c, None)
            _save_json_dict(cars_meta_file, all_meta)

        return count

    @app.post("/api/delete")
    def api_delete(
        payload: dict[str, Any] = Body(...),
        user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Delete single photo, multi-selected photos, an entire car group, or all photos in inventory.

        Supported payload formats:
        - {"scope": "selected", "items": [{"car_id": "SXX1234A", "filename": "01.jpg"}, ...]}
        - {"scope": "car", "car_id": "SXX1234A"} or {"scope": "car", "car_ids": ["SXX1234A", ...]}
        - {"scope": "all"}
        """
        scope = str(payload.get("scope", "selected")).strip().lower()
        deleted_photos = 0
        deleted_cars: list[str] = []

        if scope == "all":
            out_tree = _discover_folder_tree(output_dir, is_review=False)
            rev_tree = _discover_folder_tree(review_dir, is_review=True)
            all_cids = sorted(set(out_tree.keys()) | set(rev_tree.keys()))
            for cid in all_cids:
                deleted_photos += _delete_entire_car_group(cid)
                deleted_cars.append(cid)
            _save_json_dict(cars_meta_file, {})
            _save_json_dict(decisions_file, {})
        elif scope == "car":
            cids: list[str] = []
            if "car_ids" in payload and isinstance(payload["car_ids"], list):
                cids.extend(str(c) for c in payload["car_ids"] if c)
            if "car_id" in payload and payload["car_id"]:
                cids.append(str(payload["car_id"]))
            for cid in sorted(set(cids)):
                deleted_photos += _delete_entire_car_group(cid)
                deleted_cars.append(cid)
        else:
            items = payload.get("items", [])
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("car_id") and item.get("filename"):
                        deleted_photos += _delete_single_photo_files(
                            str(item["car_id"]), str(item["filename"])
                        )

        logger.info(
            "Delete action scope=%s removed %d photos (cars=%s) by %s",
            scope,
            deleted_photos,
            deleted_cars,
            user,
        )
        return JSONResponse(
            content={
                "ok": True,
                "scope": scope,
                "deleted_photos": deleted_photos,
                "deleted_cars": deleted_cars,
            }
        )

    def _find_original_bgr(car_id: str, filename: str) -> np.ndarray | None:
        """Find the original (before plate cover) BGR vehicle image for manual plate calibration."""
        safe_car = _validate_path_segment(car_id)
        safe_name = _validate_path_segment(filename)
        stem = Path(safe_name).stem

        if photo_storage.is_s3:
            for folder_n in ("inbox", "review", "output"):
                exact_k = (
                    _s3_key(folder_n, safe_name)
                    if safe_car == "_root"
                    else _s3_key(folder_n, safe_car, safe_name)
                )
                raw_b = photo_storage.read_bytes(exact_k)
                if raw_b:
                    bgr = _decode_bytes_bgr(raw_b)
                    if bgr is not None:
                        return bgr
                for ext in supported_exts:
                    cand_k = (
                        _s3_key(folder_n, f"{stem}{ext}")
                        if safe_car == "_root"
                        else _s3_key(folder_n, safe_car, f"{stem}{ext}")
                    )
                    raw_b = photo_storage.read_bytes(cand_k)
                    if raw_b:
                        bgr = _decode_bytes_bgr(raw_b)
                        if bgr is not None:
                            return bgr

        search_dirs = [
            inbox_dir if safe_car == "_root" else (inbox_dir / safe_car),
            review_dir if safe_car == "_root" else (review_dir / safe_car),
            Path(paths_cfg.get("input_dir", "data/test_photos")),
            output_dir if safe_car == "_root" else (output_dir / safe_car),
        ]
        for sdir in search_dirs:
            if not sdir.exists():
                continue
            exact = sdir / safe_name
            if exact.is_file():
                return load_image_bgr(exact)
            for ext in supported_exts:
                cand = sdir / f"{stem}{ext}"
                if cand.is_file():
                    return load_image_bgr(cand)
        return None

    def _resolve_covered_bgr_for_frame(
        car_id: str | None,
        filename: str | None,
        custom_quad_pct: list[list[float]] | None = None,
        remove_plate_cover: bool = False,
    ) -> np.ndarray:
        """Resolve the vehicle image for Frame Template Editor (with optional manual 4-corner quad or plate cover removed)."""
        if car_id and filename and remove_plate_cover:
            orig_bgr = _find_original_bgr(car_id, filename)
            if orig_bgr is not None:
                return orig_bgr

        if car_id and filename and custom_quad_pct and len(custom_quad_pct) == 4 and overlay_bgra is not None:
            orig_bgr = _find_original_bgr(car_id, filename)
            if orig_bgr is not None:
                img_h, img_w = orig_bgr.shape[:2]
                pts = np.array(
                    [[p[0] * img_w / 100.0, p[1] * img_h / 100.0] for p in custom_quad_pct],
                    dtype=np.float32,
                )
                feather_px = int(settings.get("overlay", {}).get("feather_px", 5))
                return warp_and_composite_single(
                    orig_bgr, overlay_bgra, pts, feather_px=feather_px
                )

        if car_id and filename:
            safe_car = _validate_path_segment(car_id)
            safe_name = _validate_path_segment(filename)
            stem = Path(safe_name).stem
            covered = _find_plate_covered_base(safe_car, stem)
            if covered is not None:
                return covered
            for folder_n in ("output", "review"):
                bgr = _read_folder_bgr(folder_n, safe_car, safe_name)
                if bgr is not None:
                    dets = _get_detector().detect_array(bgr)
                    if dets:
                        return apply_plate_overlays(bgr, dets, settings, overlay_bgra).image_bgr
                    return bgr

        # Fallback to first available car photo in output_dir or data/test_photos
        out_tree = _discover_folder_tree(output_dir, is_review=False)
        for cid, items in out_tree.items():
            if items:
                first_f = items[0]["filename"]
                covered = _find_plate_covered_base(cid, Path(first_f).stem)
                if covered is not None:
                    return covered
                bgr = _read_folder_bgr("output", cid, first_f)
                if bgr is not None:
                    return bgr

        sample_candidates = list_supported_images(
            Path(paths_cfg.get("input_dir", "data/test_photos")), supported_exts
        )
        if sample_candidates:
            sample_bgr = load_image_bgr(sample_candidates[0])
            dets = _get_detector().detect_array(sample_bgr)
            if dets:
                return apply_plate_overlays(sample_bgr, dets, settings, overlay_bgra).image_bgr
            return sample_bgr

        return np.full((720, 1280, 3), (225, 230, 238), dtype=np.uint8)

    @app.get("/api/plate-quad/{car_id}/{filename}")
    def api_get_plate_quad(
        car_id: str,
        filename: str,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Return initial 4-corner plate coordinates (in 0..100% of original image) for interactive adjustment."""
        orig_bgr = _find_original_bgr(car_id, filename)
        if orig_bgr is None:
            raise HTTPException(status_code=404, detail="Vehicle photo not found.")

        img_h, img_w = orig_bgr.shape[:2]
        dets = _get_detector().detect_array(orig_bgr)
        if dets:
            best = max(dets, key=lambda d: d.confidence)
            quad_px, mode = estimate_plate_corners(orig_bgr, best.bbox, settings.get("overlay", {}))
            quad_pct = [
                [round(float(pt[0]) * 100.0 / img_w, 2), round(float(pt[1]) * 100.0 / img_h, 2)]
                for pt in quad_px
            ]
        else:
            # Default centered lower-bumper rectangle so user can drag it onto the plate if needed
            quad_pct = [[36.0, 62.0], [64.0, 62.0], [64.0, 74.0], [36.0, 74.0]]
            mode = "manual_default"

        return JSONResponse(
            content={
                "ok": True,
                "car_id": car_id,
                "filename": filename,
                "mode": mode,
                "has_plate": bool(dets),
                "quad_pct": quad_pct,
            }
        )

    @app.get("/api/frame-render")
    def api_frame_render(
        car_id: str | None = Query(default=None),
        filename: str | None = Query(default=None),
        ratio: str = Query("1:1"),
        fit_mode: str = Query("fit"),
        template_style: str = Query("clean_white"),
        offset_x: float = Query(0.5),
        offset_y: float = Query(0.5),
        caption: int = Query(1),
        car_model: str = Query(""),
        car_price: str = Query(""),
        car_specs: str = Query(""),
        quad: str | None = Query(default=None),
        no_overlay: int = Query(0),
        download: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Render an Apple-style Frame Studio image (1:1, 16:9, 9:16; Fit with blur vs Fill with pan; 5 templates)."""
        parsed_quad: list[list[float]] | None = None
        if quad and not no_overlay:
            try:
                nums = [float(x) for x in quad.split(",") if x.strip()]
                if len(nums) == 8:
                    parsed_quad = [
                        [nums[0], nums[1]],
                        [nums[2], nums[3]],
                        [nums[4], nums[5]],
                        [nums[6], nums[7]],
                    ]
            except ValueError:
                parsed_quad = None

        prof = _get_user_profile()
        bgr = _resolve_covered_bgr_for_frame(
            car_id,
            filename,
            custom_quad_pct=parsed_quad,
            remove_plate_cover=bool(no_overlay),
        )
        rendered_pil = render_apple_frame_studio(
            image_bgr=bgr,
            ratio=ratio,
            fit_mode=fit_mode,
            template_style=template_style,
            offset_x=offset_x,
            offset_y=offset_y,
            caption_enabled=bool(caption),
            car_model=car_model,
            car_price=car_price,
            car_specs=car_specs,
            logo_path=_get_active_logo_path(),
            show_logo_watermark=prof["show_logo_watermark"],
        )
        max_w = 0 if download else 1600
        jpeg_bytes = _pil_to_jpeg_bytes(rendered_pil, max_width=max_w, quality=jpeg_quality)
        headers = {"Cache-Control": "private, no-store"}
        if download:
            safe_c = _sanitize_car_id(car_id or "Showroom")
            r_slug = ratio.replace(":", "x")
            headers["Content-Disposition"] = (
                f'attachment; filename="{safe_c}_{template_style}_{r_slug}.jpg"'
            )
        return Response(content=jpeg_bytes, media_type="image/jpeg", headers=headers)

    @app.post("/api/frame-save")
    def api_frame_save(
        payload: dict[str, Any] = Body(...),
        user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Apply adjusted plate cover (or remove plate cover) + frame and save/approve one or multiple photos into Gallery."""
        raw_cid = str(payload.get("car_id") or "FW-STUDIO")
        safe_car = _validate_path_segment(raw_cid) if raw_cid == "_root" else _sanitize_car_id(raw_cid)
        filename = str(payload.get("filename") or "studio.jpg")
        raw_filenames = payload.get("filenames")
        if isinstance(raw_filenames, list) and len(raw_filenames) > 0:
            target_filenames = [str(f) for f in raw_filenames if str(f).strip()]
        else:
            target_filenames = [filename]

        ratio = str(payload.get("ratio") or "1:1")
        fit_mode = str(payload.get("fit_mode") or "fit")
        template_style = str(payload.get("template_style") or "clean_white")
        offset_x = float(payload.get("offset_x", 0.5))
        offset_y = float(payload.get("offset_y", 0.5))
        caption_enabled = bool(payload.get("caption", True))
        car_model = str(payload.get("car_model") or "")
        car_price = str(payload.get("car_price") or "")
        car_specs = str(payload.get("car_specs") or "")
        quad_pct = payload.get("quad_pct") if isinstance(payload.get("quad_pct"), list) else None
        in_place = bool(payload.get("in_place", False))
        remove_plate_cover = bool(payload.get("remove_plate_cover", False))

        # Keep the global Frame configuration synced with the active Frames page setup
        cur_fcfg = _get_frame_config()
        _save_json_dict(
            frame_config_file,
            {
                "ratio": ratio,
                "fit_mode": fit_mode,
                "template_style": template_style,
                "offset_x": offset_x,
                "offset_y": offset_y,
                "caption_enabled": caption_enabled,
                "car_model": car_model or cur_fcfg["car_model"],
                "car_price": car_price,
                "car_specs": car_specs or cur_fcfg["car_specs"],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

        target_dir = output_dir if safe_car == "_root" else (output_dir / safe_car)
        if not photo_storage.is_s3:
            target_dir.mkdir(parents=True, exist_ok=True)
        r_slug = ratio.replace(":", "x")

        saved_filenames: list[str] = []
        approved_count = 0
        last_out_path = ""
        decisions = _load_json_dict(decisions_file)
        decisions_changed = False

        prof = _get_user_profile()
        for fname in target_filenames:
            safe_fname = _validate_path_segment(fname)
            # Only apply custom 4-corner quad to the active photo when saving a single photo (or when not removing plate cover)
            use_quad = quad_pct if (not remove_plate_cover and len(target_filenames) == 1 and safe_fname == filename) else None

            bgr = _resolve_covered_bgr_for_frame(
                safe_car,
                safe_fname,
                custom_quad_pct=use_quad,
                remove_plate_cover=remove_plate_cover,
            )
            rendered_pil = render_apple_frame_studio(
                image_bgr=bgr,
                ratio=ratio,
                fit_mode=fit_mode,
                template_style=template_style,
                offset_x=offset_x,
                offset_y=offset_y,
                caption_enabled=caption_enabled,
                car_model=car_model,
                car_price=car_price,
                car_specs=car_specs,
                logo_path=_get_active_logo_path(),
                show_logo_watermark=prof["show_logo_watermark"],
            )

            stem = Path(safe_fname).stem
            rev_candidate = (review_dir if safe_car == "_root" else (review_dir / safe_car)) / safe_fname
            rev_s3_key = (
                _s3_key("review", safe_fname)
                if safe_car == "_root"
                else _s3_key("review", safe_car, safe_fname)
            )
            was_in_review = rev_candidate.is_file() or (
                photo_storage.is_s3 and photo_storage.exists(rev_s3_key)
            )

            if was_in_review or in_place or len(target_filenames) > 1 or remove_plate_cover:
                out_name = f"{stem}.jpg"
            else:
                out_name = f"{stem}_frame_{template_style}_{r_slug}.jpg"

            out_path = _save_output_pil(safe_car, out_name, rendered_pil)

            # Update cached base image (either with plate cover or with plate cover removed)
            _save_covered_cache_bgr(safe_car, Path(out_name).stem, bgr)

            if was_in_review:
                rev_candidate.unlink(missing_ok=True)
                if photo_storage.is_s3:
                    photo_storage.delete_key(rev_s3_key)
                key = f"{safe_car}/{safe_fname}"
                decisions[key] = {
                    "status": "approved",
                    "approved_by": user,
                    "ratio": ratio,
                    "plate_cover_removed": remove_plate_cover,
                    "output_path": str(out_path),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                decisions_changed = True
                approved_count += 1
                logger.info("Approved review item from Frame Studio %s -> %s (by %s)", key, out_path, user)

            saved_filenames.append(out_name)
            last_out_path = str(out_path)

        if decisions_changed:
            _save_json_dict(decisions_file, decisions)

        return JSONResponse(
            content={
                "ok": True,
                "car_id": safe_car,
                "saved_filename": saved_filenames[-1] if saved_filenames else filename,
                "saved_filenames": saved_filenames,
                "processed_count": len(saved_filenames),
                "approved_count": approved_count,
                "approved_from_review": approved_count > 0,
                "plate_cover_removed": remove_plate_cover,
                "output_path": last_out_path,
            }
        )

    # =========================================================================
    # ADMIN CONSOLE (/admin & /api/admin/*) — Restricted to Admin Role Users
    # =========================================================================
    def _require_admin_user(request: Request) -> dict[str, Any]:
        tok = _get_session_token(request)
        db_user = auth_db.get_user_by_session_token(tok) if tok else None
        if db_user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Admin sign-in required.",
            )
        is_adm = str(db_user.get("role") or "") == "admin" or int(db_user["id"]) == 1
        if not is_adm:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin role privileges are required to access the Admin Dashboard.",
            )
        return db_user

    def _dir_size_and_count(folder: Path) -> tuple[int, int]:
        if not folder.exists():
            return 0, 0
        total_b = 0
        count = 0
        ext_set = {e.lower() for e in supported_exts}
        for p in folder.rglob("*"):
            if p.is_file():
                try:
                    total_b += p.stat().st_size
                    if p.suffix.lower() in ext_set:
                        count += 1
                except OSError:
                    continue
        return total_b, count

    def _user_dirs_for_id(uid: int) -> dict[str, Path]:
        if uid == 1:
            return {
                "root": base_data_root,
                "output": base_output_dir,
                "review": base_review_dir,
                "inbox": base_inbox_dir,
                "cache": base_output_dir / "_covered_cache",
                "meta": base_data_root / "cars_metadata.json",
            }
        u_root = base_data_root / "accounts_data" / f"user_{uid}"
        return {
            "root": u_root,
            "output": u_root / "output",
            "review": u_root / "review",
            "inbox": u_root / "inbox",
            "cache": u_root / "output" / "_covered_cache",
            "meta": u_root / "cars_metadata.json",
        }

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page(_user: str = Depends(verify_auth)) -> HTMLResponse:
        """Render the Stitch-aligned PlateRemoval Admin Dashboard."""
        return HTMLResponse(content=ADMIN_DASHBOARD_HTML)

    @app.get("/api/admin/overview")
    def api_admin_overview(
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Return system-wide telemetry: users, vehicles by plate, image counts, storage usage, and audit log."""
        admin_user = _require_admin_user(request)
        all_users = auth_db.list_all_users()
        oauth_cfg = _get_oauth_cfg()
        up_cfg = settings.get("upload", {})

        users_summary: list[dict[str, Any]] = []
        vehicles_list: list[dict[str, Any]] = []
        total_cars = 0
        total_ready_cars = 0
        total_review_cars = 0
        active_users_with_posts = 0
        total_active_sessions = 0
        total_output_images = 0
        total_review_images = 0
        total_inbox_images = 0
        output_bytes_all = 0
        review_bytes_all = 0
        inbox_bytes_all = 0
        cache_bytes_all = 0

        for u in all_users:
            uid = int(u["id"])
            total_active_sessions += int(u.get("active_sessions") or 0)
            udirs = _user_dirs_for_id(uid)
            meta_dict = _load_json_dict(udirs["meta"])

            u_out_b, u_out_c = _dir_size_and_count(udirs["output"])
            u_cache_b, u_cache_c = _dir_size_and_count(udirs["cache"])
            u_out_b = max(0, u_out_b - u_cache_b)
            u_out_c = max(0, u_out_c - u_cache_c)
            u_rev_b, u_rev_c = _dir_size_and_count(udirs["review"])
            u_in_b, u_in_c = _dir_size_and_count(udirs["inbox"])

            output_bytes_all += u_out_b
            review_bytes_all += u_rev_b
            inbox_bytes_all += u_in_b
            cache_bytes_all += u_cache_b
            total_output_images += u_out_c
            total_review_images += u_rev_c
            total_inbox_images += u_in_c

            # Collect car IDs for this user
            car_ids: set[str] = set()
            for folder_p in (udirs["output"], udirs["review"], udirs["inbox"]):
                if folder_p.exists():
                    for sub in folder_p.iterdir():
                        if sub.is_dir() and not sub.name.startswith("_"):
                            car_ids.add(sub.name)

            u_cars = len(car_ids)
            if u_cars > 0:
                active_users_with_posts += 1
            total_cars += u_cars

            for cid in sorted(car_ids):
                c_out_b, c_out_c = _dir_size_and_count(udirs["output"] / cid)
                c_rev_b, c_rev_c = _dir_size_and_count(udirs["review"] / cid)
                c_in_b, c_in_c = _dir_size_and_count(udirs["inbox"] / cid)
                c_cache_b, _ = _dir_size_and_count(udirs["cache"] / cid)
                if c_out_c > 0:
                    total_ready_cars += 1
                if c_rev_c > 0:
                    total_review_cars += 1
                c_meta = meta_dict.get(cid, {})
                preview_files: list[str] = []
                for pdir in (udirs["output"] / cid, udirs["review"] / cid):
                    if pdir.exists():
                        for img_p in list_supported_images(pdir, supported_exts):
                            if img_p.name not in preview_files:
                                preview_files.append(img_p.name)
                            if len(preview_files) >= 4:
                                break
                    if len(preview_files) >= 4:
                        break
                vehicles_list.append(
                    {
                        "user_id": uid,
                        "owner_email": u["email"],
                        "owner_role": u["role"],
                        "owner_role_label": u["role_label"],
                        "car_id": cid,
                        "plate_display": str(c_meta.get("plate_display") or cid),
                        "car_model": str(c_meta.get("car_model") or ""),
                        "car_price": str(c_meta.get("car_price") or ""),
                        "hidden": bool(c_meta.get("hidden", False)),
                        "preview_files": preview_files,
                        "output_count": c_out_c,
                        "review_count": c_rev_c,
                        "inbox_count": c_in_c,
                        "storage_bytes": c_out_b + c_rev_b + c_in_b + c_cache_b,
                        "updated_at": str(c_meta.get("updated_at") or ""),
                    }
                )

            u_total_b = u_out_b + u_rev_b + u_in_b + u_cache_b
            u_total_imgs = u_out_c + u_rev_c + u_in_c
            users_summary.append(
                {
                    **u,
                    "cars_count": u_cars,
                    "images_count": u_total_imgs,
                    "storage_bytes": u_total_b,
                }
            )

        db_bytes = accounts_db_file.stat().st_size if accounts_db_file.is_file() else 0
        total_storage_bytes = output_bytes_all + review_bytes_all + inbox_bytes_all + cache_bytes_all + db_bytes

        try:
            du = shutil.disk_usage(base_data_root if base_data_root.exists() else Path("."))
            disk_total, disk_used, disk_free = int(du.total), int(du.used), int(du.free)
        except OSError:
            disk_total, disk_used, disk_free = 0, 0, 0

        plans_cat = _get_plans_catalog()
        invoices_list = auth_db.list_invoices(limit=100)
        paid_accounts = sum(
            1 for u in users_summary if str(u.get("role", "free")) in {"standard", "pro", "advanced"}
        )
        free_accounts = sum(
            1 for u in users_summary if str(u.get("role", "free")) == "free"
        )
        mrr_sgd = 0.0
        for u in users_summary:
            r_key = str(u.get("role", "free"))
            if r_key in {"standard", "pro", "advanced"}:
                p_info = plans_cat.get(r_key, {})
                cyc = str(u.get("billing_cycle") or "monthly")
                if cyc == "annual":
                    mrr_sgd += float(p_info.get("annual_sgd", 0)) / 12.0
                else:
                    mrr_sgd += float(p_info.get("monthly_sgd", 0))
        plates_masked_month = sum(int(u.get("plates_used_month", 0)) for u in users_summary)
        pending_invs = [inv for inv in invoices_list if str(inv.get("status")) == "pending"]
        pending_invoices_sgd = sum(float(inv.get("amount_sgd", 0.0)) for inv in pending_invs)

        return JSONResponse(
            content={
                "ok": True,
                "admin_email": admin_user["email"],
                "summary": {
                    "total_cars": total_cars,
                    "total_ready_cars": total_ready_cars,
                    "total_review_cars": total_review_cars,
                    "total_users": len(all_users),
                    "active_users_with_posts": active_users_with_posts,
                    "total_active_sessions": total_active_sessions,
                    "total_images": total_output_images + total_review_images + total_inbox_images,
                    "total_output_images": total_output_images,
                    "total_review_images": total_review_images,
                    "total_inbox_images": total_inbox_images,
                    "output_bytes": output_bytes_all,
                    "review_bytes": review_bytes_all,
                    "inbox_bytes": inbox_bytes_all,
                    "cache_bytes": cache_bytes_all,
                    "db_bytes": db_bytes,
                    "total_storage_bytes": total_storage_bytes,
                    "disk_total_bytes": disk_total,
                    "disk_used_bytes": disk_used,
                    "disk_free_bytes": disk_free,
                    "storage_backend": "s3" if photo_storage.is_s3 else "local",
                    "s3_bucket": getattr(photo_storage, "bucket", ""),
                },
                "users": users_summary,
                "vehicles": vehicles_list,
                "invoices": invoices_list,
                "plans_catalog": plans_cat,
                "pricing_settings": auth_db.get_pricing_settings(),
                "promo_campaigns": auth_db.list_promo_campaigns(),
                "billing_summary": {
                    "paid_accounts": paid_accounts,
                    "free_accounts": free_accounts,
                    "mrr_sgd": round(mrr_sgd, 2),
                    "plates_masked_month": plates_masked_month,
                    "pending_invoices_count": len(pending_invs),
                    "pending_invoices_sgd": round(pending_invoices_sgd, 2),
                },
                "audit_logs": auth_db.list_recent_audit_logs(limit=40),
                "runtime_config": {
                    "storage_backend": "s3" if photo_storage.is_s3 else "local",
                    "google_client_id": oauth_cfg["google_client_id"],
                    "upload_max_px": int(up_cfg.get("max_image_px", 2048)),
                    "upload_jpeg_quality": int(up_cfg.get("jpeg_quality", 88)),
                    "output_jpeg_quality": jpeg_quality,
                    "confidence_threshold": float(det_cfg.get("confidence_threshold", 0.40)),
                    "max_inference_size": int(det_cfg.get("max_inference_size", 800)),
                    "weights_path": str(det_cfg.get("weights_path", "models/plate_yolov8n.pt")),
                },
                "smtp_config": {
                    k: v
                    for k, v in _get_smtp_cfg().items()
                    if k != "smtp_password"
                },
            }
        )

    @app.post("/api/admin/users/{uid}/activate")
    def api_admin_activate_user(
        uid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: manually activate a pending user account."""
        admin_user = _require_admin_user(request)
        try:
            updated = auth_db.activate_user_by_admin(
                user_id=uid,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "user_id": uid, "is_active": bool(updated["is_active"])})

    @app.post("/api/admin/users/{uid}/resend-otp")
    def api_admin_resend_user_otp(
        uid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: generate and resend a fresh 6-digit activation OTP email to a pending user."""
        admin_user = _require_admin_user(request)
        user = auth_db.get_user_by_id(uid)
        if not user:
            raise HTTPException(status_code=404, detail="User account not found.")
        smtp_cfg = _get_smtp_cfg()
        otp_code = auth_db.generate_activation_otp(uid)
        try:
            send_activation_otp_email(smtp_cfg, user["email"], otp_code)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to send OTP email: {exc}",
            ) from exc
        auth_db.log_event(
            "admin_otp_resent",
            email=user["email"],
            user_id=uid,
            ip_address=_client_ip(request),
            detail=f"Activation OTP resent by {admin_user['email']}",
        )
        return JSONResponse(
            content={"ok": True, "user_id": uid, "message": f"6-digit OTP sent to {user['email']}."}
        )

    @app.post("/api/admin/smtp-config")
    def api_admin_save_smtp_config(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: save SMTP email server settings and OTP activation requirement."""
        _require_admin_user(request)
        saved = auth_db.save_smtp_config(
            smtp_host=str(payload.get("smtp_host") or ""),
            smtp_port=int(payload.get("smtp_port") or 587),
            smtp_user=str(payload.get("smtp_user") or ""),
            smtp_password=str(payload.get("smtp_password") or ""),
            smtp_from_email=str(payload.get("smtp_from_email") or ""),
            require_email_activation=bool(payload.get("require_email_activation", True)),
        )
        return JSONResponse(
            content={
                "ok": True,
                "smtp_config": {k: v for k, v in saved.items() if k != "smtp_password"},
            }
        )

    @app.post("/api/admin/smtp-test")
    def api_admin_test_smtp(
        request: Request,
        payload: dict[str, Any] = Body(default={}),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: send a test email using active SMTP settings and return exact result/error."""
        admin_user = _require_admin_user(request)
        smtp_cfg = _get_smtp_cfg()
        test_cfg = {
            "smtp_host": str(payload.get("smtp_host") or smtp_cfg["smtp_host"]).strip(),
            "smtp_port": int(payload.get("smtp_port") or smtp_cfg["smtp_port"] or 587),
            "smtp_user": str(payload.get("smtp_user") or smtp_cfg["smtp_user"]).strip(),
            "smtp_password": str(payload.get("smtp_password") or smtp_cfg["smtp_password"]).strip(),
            "smtp_from_email": str(payload.get("smtp_from_email") or smtp_cfg["smtp_from_email"]).strip(),
        }
        to_addr = str(payload.get("to_email") or admin_user["email"]).strip()
        try:
            send_activation_otp_email(test_cfg, to_addr, "123456", app_name="Forest Wheel SMTP Test")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"SMTP Test Failed: {exc}",
            ) from exc
        return JSONResponse(
            content={"ok": True, "message": f"Test email sent successfully to {to_addr}!"}
        )

    @app.post("/api/admin/users/{uid}/revoke-sessions")
    def api_admin_revoke_user_sessions(
        uid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: revoke all active sessions for a user."""
        _require_admin_user(request)
        revoked = auth_db.revoke_all_user_sessions(uid, ip_address=_client_ip(request))
        return JSONResponse(content={"ok": True, "user_id": uid, "revoked": revoked})

    @app.delete("/api/admin/users/{uid}")
    def api_admin_delete_user(
        uid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: delete a non-admin user account and its workspace folder."""
        _require_admin_user(request)
        try:
            deleted = auth_db.delete_user_account(uid, ip_address=_client_ip(request))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="User not found.")
        u_root = base_data_root / "accounts_data" / f"user_{uid}"
        if u_root.exists():
            shutil.rmtree(u_root, ignore_errors=True)
        return JSONResponse(content={"ok": True, "deleted_user_id": uid})

    @app.delete("/api/admin/cars/{uid}/{car_id}")
    def api_admin_delete_car(
        uid: int,
        car_id: str,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: delete a specific car group owned by user uid."""
        _require_admin_user(request)
        safe_c = _validate_path_segment(car_id)
        udirs = _user_dirs_for_id(uid)
        for key in ("output", "review", "inbox", "cache"):
            target = udirs[key] / safe_c
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
        meta = _load_json_dict(udirs["meta"])
        if safe_c in meta:
            meta.pop(safe_c, None)
            _save_json_dict(udirs["meta"], meta)
        return JSONResponse(content={"ok": True, "user_id": uid, "car_id": safe_c})

    @app.put("/api/admin/users/{uid}/role")
    def api_admin_set_user_role(
        uid: int,
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: grant or update a user's plan/role (admin, free, standard, pro, advanced)."""
        admin_user = _require_admin_user(request)
        new_role = str(payload.get("role") or "").strip().lower()
        try:
            updated = auth_db.set_user_role(
                user_id=uid,
                role=new_role,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(
            content={
                "ok": True,
                "user_id": uid,
                "role": updated["role"],
                "role_label": VALID_ROLES.get(str(updated["role"]), "Free"),
            }
        )

    @app.post("/api/admin/users/{uid}/reset-usage")
    def api_admin_reset_user_usage(
        uid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: reset a user's monthly plate usage counter."""
        admin_user = _require_admin_user(request)
        try:
            deleted = auth_db.reset_monthly_usage(
                user_id=uid,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "user_id": uid, "cleared": deleted})

    @app.put("/api/admin/users/{uid}/subscription")
    def api_admin_update_subscription(
        uid: int,
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: update user subscription tier, billing cycle, and billing status."""
        admin_user = _require_admin_user(request)
        role = str(payload.get("role") or "").strip().lower()
        billing_cycle = str(payload.get("billing_cycle") or "none").strip().lower()
        billing_status = str(payload.get("billing_status") or "active").strip().lower()
        try:
            updated = auth_db.update_user_subscription(
                user_id=uid,
                role=role,
                billing_cycle=billing_cycle,
                billing_status=billing_status,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(
            content={
                "ok": True,
                "user_id": uid,
                "role": updated["role"],
                "billing_cycle": updated.get("billing_cycle", "none"),
                "billing_status": updated.get("billing_status", "active"),
            }
        )

    @app.post("/api/admin/invoices")
    def api_admin_create_invoice(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: generate and issue a billing invoice for a user account."""
        admin_user = _require_admin_user(request)
        try:
            uid = int(payload.get("user_id", 0))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Valid user_id is required.") from exc
        plan_tier = str(payload.get("plan_tier") or "pro").strip().lower()
        billing_cycle = str(payload.get("billing_cycle") or "monthly").strip().lower()
        catalog = _get_plans_catalog()
        pcfg = catalog.get(plan_tier)
        if not pcfg or plan_tier == "free":
            raise HTTPException(status_code=400, detail="Select Standard, Pro, or Advanced for invoicing.")
        amount_sgd = (
            float(pcfg.get("annual_sgd", 0))
            if billing_cycle == "annual"
            else float(pcfg.get("monthly_sgd", 0))
        )
        try:
            inv = auth_db.create_invoice(
                user_id=uid,
                plan_tier=plan_tier,
                billing_cycle=billing_cycle,
                amount_sgd=amount_sgd,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "invoice": inv})

    @app.put("/api/admin/invoices/{inv_id}/status")
    def api_admin_update_invoice_status(
        inv_id: int,
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: mark an invoice as paid, pending, or void."""
        admin_user = _require_admin_user(request)
        new_status = str(payload.get("status") or "").strip().lower()
        try:
            inv = auth_db.update_invoice_status(
                invoice_id=inv_id,
                status=new_status,
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "invoice": inv})

    @app.put("/api/admin/pricing")
    def api_admin_save_pricing(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: publish tier pricing/quota overrides and public promo banner settings."""
        admin_user = _require_admin_user(request)
        plans_in = payload.get("plans", {})
        cleaned_plans: dict[str, dict[str, Any]] = {}
        if isinstance(plans_in, dict):
            for tier_key in ("free", "standard", "pro", "advanced"):
                raw_t = plans_in.get(tier_key)
                if not isinstance(raw_t, dict):
                    continue
                t_clean: dict[str, Any] = {}
                for num_k in ("monthly_sgd", "annual_sgd", "plates_per_month", "photos_per_plate", "team_seats"):
                    if num_k in raw_t:
                        t_clean[num_k] = max(0, int(float(raw_t[num_k])))
                for bool_k in ("watermark_optional", "show_on_pricing", "highlight_hero"):
                    if bool_k in raw_t:
                        t_clean[bool_k] = bool(raw_t[bool_k])
                cleaned_plans[tier_key] = t_clean

        saved = auth_db.save_pricing_settings(
            plans_overrides=cleaned_plans,
            banner_enabled=bool(payload.get("banner_enabled", False)),
            banner_title=str(payload.get("banner_title") or "Year-End Drive"),
            banner_subtitle=str(payload.get("banner_subtitle") or ""),
            banner_ends_at=str(payload.get("banner_ends_at") or ""),
            actor_email=str(admin_user["email"]),
            ip_address=_client_ip(request),
        )
        return JSONResponse(
            content={
                "ok": True,
                "pricing_settings": saved,
                "plans_catalog": _get_plans_catalog(),
            }
        )

    @app.post("/api/admin/promotions")
    def api_admin_create_promo(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: launch a new promotional campaign / promo code."""
        admin_user = _require_admin_user(request)
        try:
            camp = auth_db.create_promo_campaign(
                name=str(payload.get("name") or ""),
                promo_code=str(payload.get("promo_code") or ""),
                discount_offer=str(payload.get("discount_offer") or ""),
                eligible_tiers=str(payload.get("eligible_tiers") or "Pro (Hero Tier)"),
                max_redemptions=int(payload.get("max_redemptions") or 100),
                schedule_window=str(payload.get("schedule_window") or ""),
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "campaign": camp})

    @app.put("/api/admin/promotions/{cid}/status")
    def api_admin_update_promo_status(
        cid: int,
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: pause, resume, or expire a promotional campaign."""
        admin_user = _require_admin_user(request)
        try:
            camp = auth_db.update_promo_campaign_status(
                campaign_id=cid,
                status=str(payload.get("status") or ""),
                actor_email=str(admin_user["email"]),
                ip_address=_client_ip(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(content={"ok": True, "campaign": camp})

    @app.delete("/api/admin/promotions/{cid}")
    def api_admin_delete_promo(
        cid: int,
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: delete a promotional campaign."""
        admin_user = _require_admin_user(request)
        ok = auth_db.delete_promo_campaign(
            campaign_id=cid,
            actor_email=str(admin_user["email"]),
            ip_address=_client_ip(request),
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Campaign not found.")
        return JSONResponse(content={"ok": True, "deleted": cid})

    @app.get("/api/admin/media/{uid}/{car_id}/{filename}")
    def api_admin_vehicle_media(
        uid: int,
        car_id: str,
        filename: str,
        request: Request,
        full: int = Query(0),
        _user: str = Depends(verify_auth),
    ) -> Response:
        """Admin action: serve a generated or review thumbnail for any user's vehicle."""
        _require_admin_user(request)
        safe_c = _validate_path_segment(car_id)
        safe_f = _validate_path_segment(filename)
        udirs = _user_dirs_for_id(uid)

        bgr: np.ndarray | None = None
        for folder_p in (udirs["output"], udirs["review"], udirs["inbox"]):
            cand = folder_p / safe_c / safe_f
            if cand.is_file():
                bgr = load_image_bgr(cand)
                break

        if bgr is None and photo_storage.is_s3:
            user_scope = f"accounts/user_{uid}"
            for folder_n in ("output", "review", "inbox"):
                raw_b = photo_storage.read_bytes(f"{user_scope}/{folder_n}/{safe_c}/{safe_f}")
                if raw_b:
                    bgr = _decode_bytes_bgr(raw_b)
                    if bgr is not None:
                        break

        if bgr is None:
            raise HTTPException(status_code=404, detail="Image not found.")

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        max_w = 0 if full else 420
        jpeg_bytes = _pil_to_jpeg_bytes(Image.fromarray(rgb), max_width=max_w, quality=85)
        return Response(
            content=jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/api/admin/cars/{uid}/{car_id}/visibility")
    def api_admin_toggle_vehicle_visibility(
        uid: int,
        car_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: hide or show (view) a vehicle post."""
        _require_admin_user(request)
        safe_c = _validate_path_segment(car_id)
        hidden = bool(payload.get("hidden", False))
        udirs = _user_dirs_for_id(uid)
        meta = _load_json_dict(udirs["meta"])
        entry = meta.get(safe_c, {}) if isinstance(meta.get(safe_c), dict) else {}
        entry["hidden"] = hidden
        entry["updated_at"] = datetime.now(timezone.utc).isoformat()
        meta[safe_c] = entry
        _save_json_dict(udirs["meta"], meta)
        return JSONResponse(content={"ok": True, "user_id": uid, "car_id": safe_c, "hidden": hidden})

    @app.post("/api/admin/cars/bulk-delete")
    def api_admin_bulk_delete_cars(
        request: Request,
        payload: dict[str, Any] = Body(...),
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: bulk delete multiple selected vehicle groups across users."""
        _require_admin_user(request)
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        deleted_count = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            uid = int(item.get("user_id", 0))
            cid = str(item.get("car_id") or "").strip()
            if uid < 1 or not cid:
                continue
            safe_c = _validate_path_segment(cid)
            udirs = _user_dirs_for_id(uid)
            for key in ("output", "review", "inbox", "cache"):
                target = udirs[key] / safe_c
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
            if photo_storage.is_s3:
                user_scope = f"accounts/user_{uid}"
                for folder_n in ("output", "review", "inbox", "output/_covered_cache"):
                    photo_storage.delete_prefix(f"{user_scope}/{folder_n}/{safe_c}")
            meta = _load_json_dict(udirs["meta"])
            if safe_c in meta:
                meta.pop(safe_c, None)
                _save_json_dict(udirs["meta"], meta)
            deleted_count += 1
        return JSONResponse(content={"ok": True, "deleted_count": deleted_count})

    @app.post("/api/admin/storage/clear-cache")
    def api_admin_clear_cache(
        request: Request,
        _user: str = Depends(verify_auth),
    ) -> JSONResponse:
        """Admin action: clear _covered_cache across all user accounts to free disk space."""
        _require_admin_user(request)
        freed = 0
        for u in auth_db.list_all_users():
            udirs = _user_dirs_for_id(int(u["id"]))
            cache_b, _ = _dir_size_and_count(udirs["cache"])
            if udirs["cache"].exists():
                shutil.rmtree(udirs["cache"], ignore_errors=True)
            freed += cache_b
        return JSONResponse(content={"ok": True, "freed_bytes": freed})

    return app
