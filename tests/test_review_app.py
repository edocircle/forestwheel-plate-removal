"""Unit tests for the Phase 5 FastAPI review web application."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

from fwphotos.detect import Detection, PlateDetector
from fwphotos.review_app import create_review_app


class _ReviewStubDetector(PlateDetector):
    """Stub detector for review web app tests."""

    def __init__(self) -> None:
        super().__init__(weights_path=Path("models/dummy.pt"), confidence_threshold=0.40)

    def detect_array(
        self, image_bgr: np.ndarray, min_conf: float | None = None
    ) -> list[Detection]:
        return [Detection(bbox=(40, 40, 140, 80), confidence=0.35)]


def _setup_review_fixture(tmp_path: Path) -> tuple[TestClient, Path, Path, Path]:
    """Create a test review/ and output/ hierarchy with two cars in review/."""
    review_dir = tmp_path / "review"
    output_dir = tmp_path / "output"
    decisions_file = tmp_path / "review_decisions.json"
    state_file = tmp_path / "processed_state.json"

    car_dir = review_dir / "SBA8888X"
    car_dir.mkdir(parents=True)

    img1 = np.full((200, 300, 3), (60, 90, 140), dtype=np.uint8)
    cv2.imwrite(str(car_dir / "01_rear_angle.jpg"), img1)
    cv2.imwrite(str(car_dir / "02_interior.jpg"), img1)

    state_file.write_text(
        json.dumps(
            {
                "01_rear_angle.jpg": {"reason": "low_confidence (0.3500 < 0.4000)"},
                "02_interior.jpg": {"reason": "no_plate_detected"},
            }
        ),
        encoding="utf-8",
    )

    env = {
        "FW_REVIEW_USER": "reviewer",
        "FW_REVIEW_PASS": "s3cr3t-pass",
    }

    app = create_review_app(
        config_path=Path("config/settings.yaml"),
        review_dir_override=review_dir,
        output_dir_override=output_dir,
        decisions_file_override=decisions_file,
        state_file_override=state_file,
        detector=_ReviewStubDetector(),
        env=env,
    )
    return TestClient(app), review_dir, output_dir, decisions_file


def test_app_opens_directly_without_login_by_default(tmp_path: Path) -> None:
    """By default (require_auth=false), opening the app and its endpoints requires no login popup."""
    client, _, _, _ = _setup_review_fixture(tmp_path)

    resp_home = client.get("/")
    assert resp_home.status_code == 200
    assert "WWW-Authenticate" not in resp_home.headers

    resp_items = client.get("/api/items")
    assert resp_items.status_code == 200


def test_unauthenticated_requests_rejected_when_require_auth_enabled(tmp_path: Path) -> None:
    """When FW_REQUIRE_AUTH=1 is enabled, endpoints reject unauthenticated or wrong-password requests."""
    review_dir = tmp_path / "review_auth"
    output_dir = tmp_path / "output_auth"
    decisions_file = tmp_path / "decisions_auth.json"
    state_file = tmp_path / "state_auth.json"
    car_dir = review_dir / "SBA8888X"
    car_dir.mkdir(parents=True)
    img1 = np.full((200, 300, 3), (60, 90, 140), dtype=np.uint8)
    cv2.imwrite(str(car_dir / "01_rear_angle.jpg"), img1)
    cv2.imwrite(str(car_dir / "02_interior.jpg"), img1)
    state_file.write_text("{}", encoding="utf-8")

    app = create_review_app(
        config_path=Path("config/settings.yaml"),
        review_dir_override=review_dir,
        output_dir_override=output_dir,
        decisions_file_override=decisions_file,
        state_file_override=state_file,
        detector=_ReviewStubDetector(),
        env={"FW_REVIEW_USER": "reviewer", "FW_REVIEW_PASS": "s3cr3t-pass", "FW_REQUIRE_AUTH": "1"},
    )
    client = TestClient(app)

    endpoints = [
        ("GET", "/"),
        ("GET", "/api/items"),
        ("GET", "/media/before/SBA8888X/01_rear_angle.jpg"),
        ("GET", "/media/after/SBA8888X/01_rear_angle.jpg"),
        ("POST", "/api/approve/SBA8888X/01_rear_angle.jpg"),
        ("POST", "/api/reject/SBA8888X/02_interior.jpg"),
    ]
    for method, url in endpoints:
        # No credentials
        resp_no_auth = client.request(method, url)
        assert resp_no_auth.status_code == 401
        assert "Basic" in resp_no_auth.headers.get("WWW-Authenticate", "")

        # Wrong password
        resp_bad_auth = client.request(method, url, auth=("reviewer", "wrong"))
        assert resp_bad_auth.status_code == 401


def test_authenticated_dashboard_and_before_after_thumbnails(tmp_path: Path) -> None:
    """Authenticated user sees car cards, logged reasons, and valid JPEG before/after thumbnails."""
    client, _, _, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    resp = client.get("/", auth=auth)
    assert resp.status_code == 200
    assert "SBA8888X" in resp.text
    assert "01_rear_angle.jpg" in resp.text
    assert "low_confidence (0.3500 < 0.4000)" in resp.text
    assert "no_plate_detected" in resp.text

    before_resp = client.get("/media/before/SBA8888X/01_rear_angle.jpg", auth=auth)
    assert before_resp.status_code == 200
    assert before_resp.headers["content-type"] == "image/jpeg"
    assert before_resp.content[:2] == b"\xff\xd8"  # JPEG magic bytes

    after_resp = client.get("/media/after/SBA8888X/01_rear_angle.jpg", auth=auth)
    assert after_resp.status_code == 200
    assert after_resp.headers["content-type"] == "image/jpeg"
    assert after_resp.content[:2] == b"\xff\xd8"


def test_approve_moves_to_output_and_reject_marks_rejected_in_review(
    tmp_path: Path,
) -> None:
    """Approve writes composed image to output/ and removes from review/; Reject keeps in review/ marked rejected."""
    client, review_dir, output_dir, decisions_file = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # 1. Approve 01_rear_angle.jpg
    app_resp = client.post("/api/approve/SBA8888X/01_rear_angle.jpg", auth=auth)
    assert app_resp.status_code == 200
    assert app_resp.json()["status"] == "approved"

    # File moved from review/SBA8888X/01_rear_angle.jpg -> output/SBA8888X/01_rear_angle.jpg
    assert not (review_dir / "SBA8888X" / "01_rear_angle.jpg").exists()
    assert (output_dir / "SBA8888X" / "01_rear_angle.jpg").exists()

    # 2. Reject 02_interior.jpg
    rej_resp = client.post("/api/reject/SBA8888X/02_interior.jpg", auth=auth)
    assert rej_resp.status_code == 200
    assert rej_resp.json()["status"] == "rejected"

    # File stays in review/ and is marked rejected in decisions JSON and UI
    assert (review_dir / "SBA8888X" / "02_interior.jpg").exists()
    decisions = json.loads(decisions_file.read_text(encoding="utf-8"))
    assert decisions["SBA8888X/02_interior.jpg"]["status"] == "rejected"

    items_resp = client.get("/api/items", auth=auth).json()
    remaining = items_resp["cars"]["SBA8888X"]
    assert len(remaining) == 1
    assert remaining[0]["filename"] == "02_interior.jpg"
    assert remaining[0]["status"] == "rejected"


def test_multi_file_upload_and_aspect_ratio_crops(tmp_path: Path) -> None:
    """POST /api/upload processes multiple files and serves 1:1, 16:9, and 9:16 template crops."""
    client, _, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # Create two synthetic JPEG images in memory
    img = np.full((240, 360, 3), (45, 90, 65), dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (140, 80), (245, 245, 245), -1)
    _, jpg_buf = cv2.imencode(".jpg", img)
    jpg_bytes = jpg_buf.tobytes()

    # Use a high-confidence detector stub for upload
    class _HighConfDetector(PlateDetector):
        def __init__(self) -> None:
            super().__init__(weights_path=Path("models/dummy.pt"), confidence_threshold=0.40)

        def detect_array(
            self, image_bgr: np.ndarray, min_conf: float | None = None
        ) -> list[Detection]:
            return [Detection(bbox=(40, 40, 140, 80), confidence=0.95)]

    app = create_review_app(
        config_path=Path("config/settings.yaml"),
        review_dir_override=tmp_path / "review2",
        output_dir_override=output_dir,
        inbox_dir_override=tmp_path / "inbox2",
        decisions_file_override=tmp_path / "decisions2.json",
        state_file_override=tmp_path / "state2.json",
        detector=_HighConfDetector(),
        env={"FW_REVIEW_USER": "reviewer", "FW_REVIEW_PASS": "s3cr3t-pass"},
    )
    upload_client = TestClient(app)

    files = [
        ("files", ("front_view.jpg", jpg_bytes, "image/jpeg")),
        ("files", ("rear_view.jpg", jpg_bytes, "image/jpeg")),
    ]
    up_resp = upload_client.post(
        "/api/upload",
        data={"car_id": "FW-2026-GT3", "ratio": "16:9"},
        files=files,
        auth=auth,
    )
    assert up_resp.status_code == 200
    payload = up_resp.json()
    assert payload["car_id"] == "FW-2026-GT3"
    assert payload["processed_count"] == 2
    assert payload["output_count"] == 2

    # Verify 1:1, 16:9, and 9:16 crops can be fetched via /media/output/ and /api/export/
    for ratio in ("1:1", "16:9", "9:16"):
        media_resp = upload_client.get(
            f"/media/output/FW-2026-GT3/front_view.jpg?ratio={ratio}&download=1",
            auth=auth,
        )
        assert media_resp.status_code == 200
        assert media_resp.content[:2] == b"\xff\xd8"

    zip_resp = upload_client.get("/api/export/FW-2026-GT3?ratio=9:16", auth=auth)
    assert zip_resp.status_code == 200
    assert zip_resp.headers["content-type"] == "application/zip"


def test_apple_frame_studio_fit_blur_and_fill_templates(tmp_path: Path) -> None:
    """Verify Frame Template Editor renders 1:1, 16:9, 9:16 in Fit (blurred BG) & Fill modes across all 5 Apple templates."""
    client, _, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # Approve one image so output/SBA8888X/01_rear_angle.jpg exists
    client.post("/api/approve/SBA8888X/01_rear_angle.jpg", auth=auth)

    for style in ("clean_white", "soft_grey", "minimal_border", "rounded_card", "glass_overlay"):
        for fit_mode in ("fit", "fill"):
            resp = client.get(
                f"/api/frame-render?car_id=SBA8888X&filename=01_rear_angle.jpg"
                f"&ratio=1:1&fit_mode={fit_mode}&template_style={style}"
                f"&offset_x=0.35&offset_y=0.65&caption=1&car_model=Porsche+911&car_price=$248,900",
                auth=auth,
            )
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "image/jpeg"
            assert resp.content[:2] == b"\xff\xd8"

    # Save framed image to Gallery
    save_resp = client.post(
        "/api/frame-save",
        json={
            "car_id": "SBA8888X",
            "filename": "01_rear_angle.jpg",
            "ratio": "16:9",
            "fit_mode": "fit",
            "template_style": "rounded_card",
            "caption": True,
            "car_model": "2023 Porsche 911 GT3",
            "car_price": "$248,900",
        },
        auth=auth,
    )
    assert save_resp.status_code == 200
    saved_name = save_resp.json()["saved_filename"]
    assert (output_dir / "SBA8888X" / saved_name).exists()


def test_car_management_edit_and_delete_scopes(tmp_path: Path) -> None:
    """Verify editing car group metadata, single delete, multi-select delete, car group delete, and delete all."""
    client, review_dir, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # Add a second car group in output_dir
    car2 = output_dir / "SXX1234A"
    car2.mkdir(parents=True)
    sample_img = np.full((180, 260, 3), (100, 120, 140), dtype=np.uint8)
    cv2.imwrite(str(car2 / "a.jpg"), sample_img)
    cv2.imwrite(str(car2 / "b.jpg"), sample_img)
    cv2.imwrite(str(car2 / "c.jpg"), sample_img)

    # 1. Edit car group metadata & rename SXX1234A -> SXX9999Z
    edit_resp = client.put(
        "/api/cars/SXX1234A",
        json={
            "new_car_id": "SXX9999Z",
            "plate_display": "SXX 9999 Z",
            "car_model": "BMW M3 Touring",
            "car_price": "$312,000",
        },
        auth=auth,
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["car_id"] == "SXX9999Z"
    assert (output_dir / "SXX9999Z" / "a.jpg").exists()

    # 2. Multi-select delete two photos (a.jpg and b.jpg)
    del_sel = client.post(
        "/api/delete",
        json={
            "scope": "selected",
            "items": [
                {"car_id": "SXX9999Z", "filename": "a.jpg"},
                {"car_id": "SXX9999Z", "filename": "b.jpg"},
            ],
        },
        auth=auth,
    )
    assert del_sel.status_code == 200
    assert del_sel.json()["deleted_photos"] == 2
    assert not (output_dir / "SXX9999Z" / "a.jpg").exists()
    assert (output_dir / "SXX9999Z" / "c.jpg").exists()

    # 3. Delete entire car group SXX9999Z
    del_car = client.post(
        "/api/delete",
        json={"scope": "car", "car_id": "SXX9999Z"},
        auth=auth,
    )
    assert del_car.status_code == 200
    assert not (output_dir / "SXX9999Z").exists()

    # 4. Delete all photos in inventory
    del_all = client.post(
        "/api/delete",
        json={"scope": "all"},
        auth=auth,
    )
    assert del_all.status_code == 200
    assert not (review_dir / "SBA8888X").exists()


def test_frame_config_preset_and_custom_plate_overlay(tmp_path: Path) -> None:
    """Verify saving Frame preset config applies to uploads/outputs and uploading a custom plate cover works."""
    client, _, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # 1. Save global Frame configuration preset (Soft Grey, Fit to frame, 9:16)
    cfg_resp = client.post(
        "/api/frame-config",
        json={
            "ratio": "9:16",
            "fit_mode": "fit",
            "template_style": "soft_grey",
            "caption_enabled": True,
            "car_model": "Mercedes-AMG GT",
            "car_price": "$399,000",
        },
        auth=auth,
    )
    assert cfg_resp.status_code == 200
    saved_cfg = cfg_resp.json()["frame_config"]
    assert saved_cfg["ratio"] == "9:16"
    assert saved_cfg["template_style"] == "soft_grey"

    # 2. Upload a custom plate cover overlay image
    overlay_img = np.full((80, 260, 3), (10, 80, 200), dtype=np.uint8)
    _, png_buf = cv2.imencode(".png", overlay_img)
    ov_resp = client.post(
        "/api/plate-overlay",
        files=[("file", ("dealer_plate.png", png_buf.tobytes(), "image/png"))],
        auth=auth,
    )
    assert ov_resp.status_code == 200
    assert ov_resp.json()["has_custom_overlay"] is True

    # Serve active plate overlay
    get_ov = client.get("/media/plate-overlay", auth=auth)
    assert get_ov.status_code == 200
    assert get_ov.headers["content-type"] == "image/png"

    # 3. Approve review image and verify full-resolution popup endpoint works across ratios
    client.post("/api/approve/SBA8888X/01_rear_angle.jpg", auth=auth)
    full_resp = client.get(
        "/media/output/SBA8888X/01_rear_angle.jpg?ratio=9:16&full=1",
        auth=auth,
    )
    assert full_resp.status_code == 200
    assert full_resp.content[:2] == b"\xff\xd8"


def test_upload_empty_listing_price_hides_price_and_preserves_specs(tmp_path: Path) -> None:
    """When Listing Price is empty on Upload, car_price is stored as '' (no default price shown) and car_specs is saved."""
    _, _, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    class _HighConfDetector(PlateDetector):
        def __init__(self) -> None:
            super().__init__(weights_path=Path("models/dummy.pt"), confidence_threshold=0.40)

        def detect_array(
            self, image_bgr: np.ndarray, min_conf: float | None = None
        ) -> list[Detection]:
            return [Detection(bbox=(40, 40, 140, 80), confidence=0.95)]

    app = create_review_app(
        config_path=Path("config/settings.yaml"),
        review_dir_override=tmp_path / "rev_empty_price",
        output_dir_override=output_dir,
        inbox_dir_override=tmp_path / "in_empty_price",
        decisions_file_override=tmp_path / "dec_empty_price.json",
        state_file_override=tmp_path / "st_empty_price.json",
        detector=_HighConfDetector(),
        env={"FW_REVIEW_USER": "reviewer", "FW_REVIEW_PASS": "s3cr3t-pass"},
    )
    client = TestClient(app)

    img = np.full((240, 360, 3), (45, 90, 65), dtype=np.uint8)
    _, jpg_buf = cv2.imencode(".jpg", img)

    up_resp = client.post(
        "/api/upload",
        data={
            "car_id": "SGP 9999 X",
            "ratio": "16:9",
            "car_model": "2024 Honda Civic Type R",
            "car_price": "",
            "car_specs": "Championship White • 6MT",
        },
        files=[("files", ("civic.jpg", jpg_buf.tobytes(), "image/jpeg"))],
        auth=auth,
    )
    assert up_resp.status_code == 200

    st_resp = client.get("/api/state", auth=auth).json()
    car_meta = st_resp["cars_meta"]["SGP-9999-X"]
    assert car_meta["car_price"] == ""
    assert car_meta["car_specs"] == "Championship White • 6MT"


def test_interactive_plate_quad_and_approve_from_frame_studio(tmp_path: Path) -> None:
    """Verify getting initial plate quad, live rendering with custom quad, and approving a review photo from Frame Studio."""
    client, review_dir, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # 1. Fetch initial 4-corner plate coordinates for review photo
    quad_resp = client.get("/api/plate-quad/SBA8888X/01_rear_angle.jpg", auth=auth)
    assert quad_resp.status_code == 200
    qdata = quad_resp.json()
    assert qdata["ok"] is True
    assert len(qdata["quad_pct"]) == 4

    # 2. Preview render with user-adjusted tilted 4-corner coordinates
    render_resp = client.get(
        "/api/frame-render?car_id=SBA8888X&filename=01_rear_angle.jpg&ratio=1:1&quad=30,58,68,64,66,76,28,70",
        auth=auth,
    )
    assert render_resp.status_code == 200
    assert render_resp.content[:2] == b"\xff\xd8"

    # 3. Approve & Save from Frame Studio with custom quad_pct
    save_resp = client.post(
        "/api/frame-save",
        json={
            "car_id": "SBA8888X",
            "filename": "01_rear_angle.jpg",
            "ratio": "1:1",
            "fit_mode": "fit",
            "template_style": "clean_white",
            "caption": True,
            "car_model": "Porsche 911 GT3",
            "car_price": "",
            "car_specs": "PDK • Singapore",
            "in_place": True,
            "quad_pct": [[30.0, 58.0], [68.0, 64.0], [66.0, 76.0], [28.0, 70.0]],
        },
        auth=auth,
    )
    assert save_resp.status_code == 200
    sdata = save_resp.json()
    assert sdata["ok"] is True
    assert sdata["approved_from_review"] is True
    assert (output_dir / "SBA8888X" / "01_rear_angle.jpg").exists()
    assert not (review_dir / "SBA8888X" / "01_rear_angle.jpg").exists()


def test_multi_select_approve_and_remove_plate_cover_in_frame_studio(tmp_path: Path) -> None:
    """Verify multi-selecting photos in Frame Studio to remove plate cover and approve multiple images in one batch."""
    client, review_dir, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # Add two more review photos (e.g., interior and side profile) to SBA8888X
    car_rev = review_dir / "SBA8888X"
    sample_img = np.full((240, 320, 3), (85, 110, 130), dtype=np.uint8)
    cv2.imwrite(str(car_rev / "02_interior_dash.jpg"), sample_img)
    cv2.imwrite(str(car_rev / "03_side_profile.jpg"), sample_img)

    # 1. Verify live preview with no_overlay=1 (Remove Plate Cover)
    no_ov_resp = client.get(
        "/api/frame-render?car_id=SBA8888X&filename=02_interior_dash.jpg&ratio=1:1&no_overlay=1",
        auth=auth,
    )
    assert no_ov_resp.status_code == 200
    assert no_ov_resp.content[:2] == b"\xff\xd8"

    # 2. Multi-select all 3 photos and click "Remove Plate Cover" (which also approves & saves them to Gallery)
    batch_resp = client.post(
        "/api/frame-save",
        json={
            "car_id": "SBA8888X",
            "filename": "01_rear_angle.jpg",
            "filenames": [
                "01_rear_angle.jpg",
                "02_interior_dash.jpg",
                "03_side_profile.jpg",
            ],
            "ratio": "16:9",
            "fit_mode": "fit",
            "template_style": "clean_white",
            "caption": True,
            "car_model": "Porsche 911 GT3",
            "car_price": "",
            "car_specs": "PDK • Singapore",
            "in_place": True,
            "remove_plate_cover": True,
        },
        auth=auth,
    )
    assert batch_resp.status_code == 200
    bdata = batch_resp.json()
    assert bdata["ok"] is True
    assert bdata["processed_count"] == 3
    assert bdata["approved_count"] == 3
    assert bdata["plate_cover_removed"] is True

    for fn in ("01_rear_angle.jpg", "02_interior_dash.jpg", "03_side_profile.jpg"):
        assert (output_dir / "SBA8888X" / fn).exists()
        assert not (review_dir / "SBA8888X" / fn).exists()


def test_gallery_export_zip_follows_frames_page_config(tmp_path: Path) -> None:
    """Verify Gallery ZIP download follows the 1:1 Fit to frame configuration set on the Frames page."""
    import io
    import zipfile
    from PIL import Image

    client, _, output_dir, _ = _setup_review_fixture(tmp_path)
    auth = ("reviewer", "s3cr3t-pass")

    # Configure Frames page to 1:1 Fit to frame
    cfg_resp = client.post(
        "/api/frame-config",
        json={
            "ratio": "1:1",
            "fit_mode": "fit",
            "template_style": "clean_white",
            "caption_enabled": True,
        },
        auth=auth,
    )
    assert cfg_resp.status_code == 200

    # Approve image into Gallery
    client.post("/api/approve/SBA8888X/01_rear_angle.jpg", auth=auth)

    # Download ZIP from Gallery without hardcoded 16:9 override
    zip_resp = client.get("/api/export/SBA8888X", auth=auth)
    assert zip_resp.status_code == 200
    assert "SBA8888X_1x1_export.zip" in zip_resp.headers.get("content-disposition", "")

    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        names = zf.namelist()
        assert "01_rear_angle_1x1.jpg" in names
        with Image.open(io.BytesIO(zf.read("01_rear_angle_1x1.jpg"))) as exported_img:
            assert exported_img.size[0] == exported_img.size[1]


def test_user_profile_brand_logo_and_credentials_update(tmp_path: Path) -> None:
    """Verify editing dealership profile, uploading custom brand logo, rendering logo watermark, and changing login username/password."""
    client, _, _, _ = _setup_review_fixture(tmp_path)
    old_auth = ("reviewer", "s3cr3t-pass")

    # 1. Update dealership identity & enable logo watermark
    prof_resp = client.put(
        "/api/profile",
        json={
            "dealer_name": "Apex Motors SG",
            "dealer_tagline": "Luxury Showroom",
            "default_specs": "Agent Unit • Full Servicing",
            "currency_prefix": "SGD ",
            "show_logo_watermark": True,
        },
        auth=old_auth,
    )
    assert prof_resp.status_code == 200
    prof_data = prof_resp.json()["profile"]
    assert prof_data["dealer_name"] == "Apex Motors SG"
    assert prof_data["show_logo_watermark"] is True

    # 2. Upload custom brand logo
    logo_img = np.full((90, 220, 4), (30, 140, 250, 255), dtype=np.uint8)
    _, logo_buf = cv2.imencode(".png", logo_img)
    logo_up = client.post(
        "/api/profile/logo",
        files=[("file", ("apex_logo.png", logo_buf.tobytes(), "image/png"))],
        auth=old_auth,
    )
    assert logo_up.status_code == 200
    assert logo_up.json()["has_custom_logo"] is True

    # Serve active brand logo
    get_logo = client.get("/media/brand-logo", auth=old_auth)
    assert get_logo.status_code == 200
    assert get_logo.headers["content-type"] == "image/png"

    # Verify Frame Studio render succeeds with watermark enabled
    render_resp = client.get(
        "/api/frame-render?car_id=SBA8888X&filename=01_rear_angle.jpg&ratio=1:1",
        auth=old_auth,
    )
    assert render_resp.status_code == 200
    assert render_resp.content[:2] == b"\xff\xd8"

    # 3. Change username and password (wrong current_password must fail with 400)
    bad_cred = client.post(
        "/api/profile/credentials",
        json={
            "current_password": "wrong-password",
            "new_username": "apex_admin",
            "new_password": "new-strong-password",
            "confirm_password": "new-strong-password",
        },
        auth=old_auth,
    )
    assert bad_cred.status_code == 400

    # Valid credential update
    good_cred = client.post(
        "/api/profile/credentials",
        json={
            "current_password": "s3cr3t-pass",
            "new_username": "apex_admin",
            "new_password": "new-strong-password",
            "confirm_password": "new-strong-password",
        },
        auth=old_auth,
    )
    assert good_cred.status_code == 200
    assert good_cred.json()["username"] == "apex_admin"

    new_auth = ("apex_admin", "new-strong-password")
    new_prof_resp = client.get("/api/profile", auth=new_auth)
    assert new_prof_resp.status_code == 200
    assert new_prof_resp.json()["profile"]["username"] == "apex_admin"

    # Reset custom brand logo back to default
    del_logo = client.delete("/api/profile/logo", auth=new_auth)
    assert del_logo.status_code == 200
    assert del_logo.json()["has_custom_logo"] is False


def test_profile_signup_signin_google_and_password_change_without_username(tmp_path: Path) -> None:
    """Verify Profile account creation, email/password sign-in, Google email logon, logout, and password-only update."""
    client, _, _, _ = _setup_review_fixture(tmp_path)

    # 1. Create account with email & password
    reg_resp = client.post(
        "/api/profile/register",
        json={
            "email": "dealer@forestwheel.com",
            "password": "initial-pass",
            "confirm_password": "initial-pass",
        },
    )
    assert reg_resp.status_code == 200
    prof = reg_resp.json()["profile"]
    assert prof["is_logged_in"] is True
    assert prof["email"] == "dealer@forestwheel.com"
    assert prof["auth_provider"] == "email"

    # 2. Change password without sending new_username
    pw_resp = client.post(
        "/api/profile/credentials",
        json={
            "current_password": "initial-pass",
            "new_password": "updated-pass",
            "confirm_password": "updated-pass",
        },
    )
    assert pw_resp.status_code == 200

    # 3. Sign out
    out_resp = client.post("/api/profile/logout")
    assert out_resp.status_code == 200
    assert out_resp.json()["profile"]["is_logged_in"] is False

    # 4. Sign in with old password fails; sign in with new password succeeds
    bad_login = client.post(
        "/api/profile/login",
        json={"email": "dealer@forestwheel.com", "password": "initial-pass"},
    )
    assert bad_login.status_code == 400

    good_login = client.post(
        "/api/profile/login",
        json={"email": "dealer@forestwheel.com", "password": "updated-pass"},
    )
    assert good_login.status_code == 200
    assert good_login.json()["profile"]["is_logged_in"] is True

    # 5. Link the signed-in email account with a Google email (auth_provider becomes 'both')
    link_resp = client.post(
        "/api/profile/google-login",
        json={"email": "dealer.google@gmail.com", "link_account": True},
    )
    assert link_resp.status_code == 200
    l_prof = link_resp.json()["profile"]
    assert l_prof["is_logged_in"] is True
    assert l_prof["email"] == "dealer@forestwheel.com"
    assert l_prof["google_email"] == "dealer.google@gmail.com"
    assert l_prof["google_linked"] is True
    assert l_prof["auth_provider"] == "both"

    # 6. Check SQLite sessions & security audit log
    sec_resp = client.get("/api/profile/security")
    assert sec_resp.status_code == 200
    sec_data = sec_resp.json()
    assert len(sec_data["sessions"]) >= 1
    assert any(ev["event_type"] == "google_account_linked" for ev in sec_data["audit_logs"])

    # 7. Unlink Google account (allowed since password is set)
    unlink_resp = client.post("/api/profile/google-unlink")
    assert unlink_resp.status_code == 200
    assert unlink_resp.json()["profile"]["google_linked"] is False
    assert unlink_resp.json()["profile"]["auth_provider"] == "email"

    # 8. Configure Google OAuth 2.0 Client ID (Admin #1 allowed; unauthenticated rejected with 403)
    oauth_cfg_resp = client.post(
        "/api/profile/oauth-config",
        json={
            "google_client_id": "123456-test.apps.googleusercontent.com",
            "google_client_secret": "GOCSPX-testsecret",
        },
    )
    assert oauth_cfg_resp.status_code == 200
    assert oauth_cfg_resp.json()["profile"]["google_oauth_configured"] is True

    # Signed-out visitor must NOT be able to modify Google OAuth config
    client.post("/api/profile/logout")
    unauth_oauth = client.post(
        "/api/profile/oauth-config",
        json={"google_client_id": "evil", "google_client_secret": "evil"},
    )
    assert unauth_oauth.status_code == 403

    redir_resp = client.get("/api/auth/google/start?mode=login", follow_redirects=False)
    assert redir_resp.status_code == 302
    assert "accounts.google.com/o/oauth2/v2/auth" in redir_resp.headers["location"]
    assert "123456-test.apps.googleusercontent.com" in redir_resp.headers["location"]


def test_session_binding_across_upload_gallery_frames_and_profile(tmp_path: Path) -> None:
    """Verify Upload, Gallery, Frames, and Profile are isolated and bound to the signed-in account session."""
    client, _, _, _ = _setup_review_fixture(tmp_path)

    img = np.full((240, 360, 3), 180, dtype=np.uint8)
    _, buf = cv2.imencode(".jpg", img)
    jpg_bytes = buf.tobytes()

    # 1. Register Account 1 (user1@dealer.com) and customize Upload, Gallery, Frames, and Profile
    reg1 = client.post(
        "/api/profile/register",
        json={
            "email": "user1@dealer.com",
            "password": "user1-pass",
            "confirm_password": "user1-pass",
        },
    )
    assert reg1.status_code == 200

    # Account 1 updates Profile & Frames config and uploads a car photo
    client.put("/api/profile", json={"dealer_name": "Dealer One Showroom"})
    client.post(
        "/api/frame-config",
        json={"ratio": "16:9", "fit_mode": "fill", "template_style": "soft_grey"},
    )
    up1 = client.post(
        "/api/upload",
        data={"car_id": "SLR 1111 A", "ratio": "16:9", "car_model": "Dealer 1 GT"},
        files=[("files", ("car1.jpg", jpg_bytes, "image/jpeg"))],
    )
    assert up1.status_code == 200

    state1 = client.get("/api/state").json()
    assert state1["profile"]["email"] == "user1@dealer.com"
    assert state1["profile"]["dealer_name"] == "Dealer One Showroom"
    assert state1["frame_config"]["ratio"] == "16:9"
    assert state1["frame_config"]["template_style"] == "soft_grey"
    assert "SLR-1111-A" in state1["cars_review"]
    assert state1["cars_meta"]["SLR-1111-A"]["car_model"] == "Dealer 1 GT"

    # Approve car1.jpg in Frame Studio for Account 1 -> moves to Account 1's cars_output
    save1 = client.post(
        "/api/frame-save",
        json={
            "car_id": "SLR-1111-A",
            "filename": "car1.jpg",
            "ratio": "16:9",
            "fit_mode": "fill",
            "template_style": "soft_grey",
            "in_place": True,
        },
    )
    assert save1.status_code == 200
    state1_after = client.get("/api/state").json()
    assert "SLR-1111-A" in state1_after["cars_output"]

    # 2. Register Account 2 (user2@motors.sg) -> automatically switches session cookie to Account 2
    reg2 = client.post(
        "/api/profile/register",
        json={
            "email": "user2@motors.sg",
            "password": "user2-pass",
            "confirm_password": "user2-pass",
        },
    )
    assert reg2.status_code == 200

    # Account 2 starts with a clean, isolated Gallery, default Frames config, and its own Profile
    state2_initial = client.get("/api/state").json()
    assert state2_initial["profile"]["email"] == "user2@motors.sg"
    assert state2_initial["profile"]["dealer_name"] == "Forest Wheel"
    assert state2_initial["frame_config"]["ratio"] == "1:1"
    assert "SLR-1111-A" not in state2_initial["cars_output"]
    assert "SLR-1111-A" not in state2_initial["cars_review"]

    # Admin #1 upgrades Account 2 to Pro so it can test Pro glass_overlay frame style
    client.post("/api/profile/login", json={"email": "user1@dealer.com", "password": "user1-pass"})
    assert client.put("/api/admin/users/2/role", json={"role": "pro"}).status_code == 200
    client.post("/api/profile/login", json={"email": "user2@motors.sg", "password": "user2-pass"})

    # Account 2 customizes its own Profile, Frames, and uploads its own car
    client.put("/api/profile", json={"dealer_name": "Motors Two Hub"})
    client.post(
        "/api/frame-config",
        json={"ratio": "9:16", "fit_mode": "fit", "template_style": "glass_overlay"},
    )
    up2 = client.post(
        "/api/upload",
        data={"car_id": "SKL 2222 B", "ratio": "9:16", "car_model": "Motors 2 Turbo"},
        files=[("files", ("car2.jpg", jpg_bytes, "image/jpeg"))],
    )
    assert up2.status_code == 200

    state2 = client.get("/api/state").json()
    assert state2["profile"]["dealer_name"] == "Motors Two Hub"
    assert state2["frame_config"]["ratio"] == "9:16"
    assert "SKL-2222-B" in state2["cars_review"]
    assert "SLR-1111-A" not in state2["cars_output"]
    assert "SLR-1111-A" not in state2["cars_review"]

    # 3. Log back into Account 1 -> restores Account 1's Upload/Gallery cars, Frames config, and Profile
    login1 = client.post(
        "/api/profile/login",
        json={"email": "user1@dealer.com", "password": "user1-pass"},
    )
    assert login1.status_code == 200

    state1_restored = client.get("/api/state").json()
    assert state1_restored["profile"]["email"] == "user1@dealer.com"
    assert state1_restored["profile"]["dealer_name"] == "Dealer One Showroom"
    assert state1_restored["frame_config"]["ratio"] == "16:9"
    assert "SLR-1111-A" in state1_restored["cars_output"]
    assert "SKL-2222-B" not in state1_restored["cars_review"]
    assert "SKL-2222-B" not in state1_restored["cars_output"]

    # 4. Sign out -> Guest Trial mode opens Upload, Gallery, and Frames with the built-in SAMPLE-TRIAL car
    client.post("/api/profile/logout")
    guest_state = client.get("/api/state").json()
    assert guest_state["profile"]["is_logged_in"] is False
    assert "SAMPLE-TRIAL" in guest_state["cars_output"]
    assert "SLR-1111-A" not in guest_state["cars_output"]
    assert "SKL-2222-B" not in guest_state["cars_output"]

    # Verify Before (original) and After (plate removed) and Frame Studio render work for SAMPLE-TRIAL
    before_resp = client.get("/media/original/SAMPLE-TRIAL/01_front_sedan.jpg")
    assert before_resp.status_code == 200
    after_resp = client.get("/media/output/SAMPLE-TRIAL/01_front_sedan.jpg")
    assert after_resp.status_code == 200
    studio_resp = client.get(
        "/api/frame-render?car_id=SAMPLE-TRIAL&filename=01_front_sedan.jpg&ratio=1:1&template_style=rounded_card"
    )
    assert studio_resp.status_code == 200


def test_upload_resizes_large_image_to_max_2048px(tmp_path: Path) -> None:
    """Verify oversized uploads (>2048px) are downscaled to 2048px max edge while small photos are not upscaled."""
    from PIL import Image

    class _HighConfDetector(PlateDetector):
        def __init__(self) -> None:
            super().__init__(weights_path=Path("models/dummy.pt"), confidence_threshold=0.40)

        def detect_array(
            self, image_bgr: np.ndarray, min_conf: float | None = None
        ) -> list[Detection]:
            return [Detection(bbox=(40, 40, 240, 120), confidence=0.95)]

    inbox_dir = tmp_path / "inbox_resize"
    app = create_review_app(
        config_path=Path("config/settings.yaml"),
        review_dir_override=tmp_path / "rev_resize",
        output_dir_override=tmp_path / "out_resize",
        inbox_dir_override=inbox_dir,
        decisions_file_override=tmp_path / "dec_resize.json",
        state_file_override=tmp_path / "st_resize.json",
        detector=_HighConfDetector(),
    )
    client = TestClient(app)

    # 1. Oversized 3200x2400 photo -> resized to 2048x1536
    big_img = np.full((2400, 3200, 3), (60, 100, 140), dtype=np.uint8)
    _, big_buf = cv2.imencode(".jpg", big_img)

    # 2. Small 600x400 photo -> kept at 600x400 (never upscaled)
    small_img = np.full((400, 600, 3), (80, 120, 160), dtype=np.uint8)
    _, small_buf = cv2.imencode(".jpg", small_img)

    resp = client.post(
        "/api/upload",
        data={"car_id": "SGP 2048 R", "ratio": "1:1"},
        files=[
            ("files", ("big_photo.jpg", big_buf.tobytes(), "image/jpeg")),
            ("files", ("small_photo.jpg", small_buf.tobytes(), "image/jpeg")),
        ],
    )
    assert resp.status_code == 200
    assert resp.json()["output_count"] == 2

    with Image.open(inbox_dir / "SGP-2048-R" / "big_photo.jpg") as saved_big:
        assert saved_big.size == (2048, 1536)

    with Image.open(inbox_dir / "SGP-2048-R" / "small_photo.jpg") as saved_small:
        assert saved_small.size == (600, 400)


def test_admin_dashboard_overview_user_management_and_authorization(tmp_path: Path) -> None:
    """Verify /admin HTML, Admin (#1) telemetry access, non-admin 403 block, and user/vehicle management."""
    client, _, _, _ = _setup_review_fixture(tmp_path)

    # 1. /admin page loads cleanly
    page = client.get("/admin")
    assert page.status_code == 200
    assert "PlateRemoval Admin" in page.text

    # 2. Unauthenticated /api/admin/overview is rejected with 401
    assert client.get("/api/admin/overview").status_code == 401

    # 3. Register Admin (#1) and upload a photo
    r1 = client.post(
        "/api/profile/register",
        json={"email": "admin@forestwheel.com", "password": "admin-pass", "confirm_password": "admin-pass"},
    )
    assert r1.status_code == 200
    img = np.full((200, 300, 3), 120, dtype=np.uint8)
    _, buf = cv2.imencode(".jpg", img)
    client.post(
        "/api/upload",
        data={"car_id": "SBA 1000 A", "car_model": "Admin Test Car"},
        files=[("files", ("a.jpg", buf.tobytes(), "image/jpeg"))],
    )

    # 4. Register User (#2) -> non-admin must be blocked with 403 on /api/admin/overview
    r2 = client.post(
        "/api/profile/register",
        json={"email": "staff@forestwheel.com", "password": "staff-pass", "confirm_password": "staff-pass"},
    )
    assert r2.status_code == 200
    assert client.get("/api/admin/overview").status_code == 403

    # 5. Sign back in as Admin (#1) -> full telemetry returned
    client.post(
        "/api/profile/login",
        json={"email": "admin@forestwheel.com", "password": "admin-pass"},
    )
    ov_resp = client.get("/api/admin/overview")
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["summary"]["total_users"] == 2
    assert ov["summary"]["total_cars"] >= 1
    assert ov["summary"]["total_images"] >= 1
    assert ov["summary"]["total_storage_bytes"] > 0

    # 6. Admin can grant plan roles (standard, pro, advanced, admin) and reset usage
    role_p1 = client.put("/api/admin/users/2/role", json={"role": "pro"})
    assert role_p1.status_code == 200
    assert role_p1.json()["role"] == "pro"

    reset_resp = client.post("/api/admin/users/2/reset-usage")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["ok"] is True

    role_adm = client.put("/api/admin/users/2/role", json={"role": "admin"})
    assert role_adm.status_code == 200

    # User #2 now has Admin access
    client.post("/api/profile/login", json={"email": "staff@forestwheel.com", "password": "staff-pass"})
    assert client.get("/api/admin/overview").status_code == 200
    plan_adm = client.get("/api/plan")
    assert plan_adm.status_code == 200
    assert plan_adm.json()["plan"]["is_admin"] is True

    # Downgrade user #2 to free and verify Free tier gates (ZIP export & frames blocked)
    client.post("/api/profile/login", json={"email": "admin@forestwheel.com", "password": "admin-pass"})
    assert client.put("/api/admin/users/2/role", json={"role": "free"}).status_code == 200
    client.post("/api/profile/login", json={"email": "staff@forestwheel.com", "password": "staff-pass"})
    plan_free = client.get("/api/plan").json()["plan"]
    assert plan_free["tier"] == "free"
    assert plan_free["plates_per_month"] == 1
    assert plan_free["batch_zip"] is False
    assert client.get("/api/export/ANYCAR").status_code == 403
    assert client.post("/api/frame-config", json={"template_style": "glass_overlay"}).status_code == 403

    # Admin updates subscription & issues/settles an invoice for user #2
    client.post("/api/profile/login", json={"email": "admin@forestwheel.com", "password": "admin-pass"})
    sub_resp = client.put(
        "/api/admin/users/2/subscription",
        json={"role": "pro", "billing_cycle": "monthly", "billing_status": "active"},
    )
    assert sub_resp.status_code == 200
    assert sub_resp.json()["billing_cycle"] == "monthly"

    inv_resp = client.post(
        "/api/admin/invoices",
        json={"user_id": 2, "plan_tier": "pro", "billing_cycle": "monthly"},
    )
    assert inv_resp.status_code == 200
    inv = inv_resp.json()["invoice"]
    assert inv["amount_sgd"] == 29.0
    assert inv["status"] == "pending"

    ov_bill = client.get("/api/admin/overview").json()
    assert ov_bill["billing_summary"]["mrr_sgd"] == 29.0
    assert ov_bill["billing_summary"]["pending_invoices_count"] == 1

    paid_resp = client.put(f"/api/admin/invoices/{inv['id']}/status", json={"status": "paid"})
    assert paid_resp.status_code == 200
    assert paid_resp.json()["invoice"]["status"] == "paid"
    assert client.get("/api/admin/overview").json()["billing_summary"]["pending_invoices_count"] == 0

    # Admin publishes Pricing & Promotions updates and verifies public /api/plan reflects them
    pub_resp = client.put(
        "/api/admin/pricing",
        json={
            "plans": {"pro": {"monthly_sgd": 35, "annual_sgd": 350, "plates_per_month": 60}},
            "banner_enabled": True,
            "banner_title": "Year-End Drive",
            "banner_subtitle": "Save 20% on Pro",
            "banner_ends_at": "Dec 31, 2026",
        },
    )
    assert pub_resp.status_code == 200
    promo_resp = client.post(
        "/api/admin/promotions",
        json={
            "name": "Year-End Drive",
            "promo_code": "DRIVE20",
            "discount_offer": "20% OFF",
            "eligible_tiers": "Pro (Hero Tier)",
            "max_redemptions": 50,
            "schedule_window": "Dec 1 - Dec 31",
        },
    )
    assert promo_resp.status_code == 200
    cid_promo = promo_resp.json()["campaign"]["id"]
    plan_pub = client.get("/api/plan").json()
    assert plan_pub["catalog"]["pro"]["monthly_sgd"] == 35
    assert plan_pub["catalog"]["pro"]["plates_per_month"] == 60
    assert plan_pub["promo_banner"]["enabled"] is True
    assert plan_pub["promo_banner"]["active_promos"][0]["promo_code"] == "DRIVE20"
    assert client.put(f"/api/admin/promotions/{cid_promo}/status", json={"status": "paused"}).status_code == 200
    assert client.delete(f"/api/admin/promotions/{cid_promo}").status_code == 200

    # Sign back in as Admin #1, verify vehicle thumbnail + hide/show + bulk delete
    client.post("/api/profile/login", json={"email": "admin@forestwheel.com", "password": "admin-pass"})
    ov2 = client.get("/api/admin/overview").json()
    veh = next(v for v in ov2["vehicles"] if v["car_id"] == "SBA-1000-A")
    assert len(veh["preview_files"]) >= 1
    thumb_resp = client.get(f"/api/admin/media/1/SBA-1000-A/{veh['preview_files'][0]}")
    assert thumb_resp.status_code == 200

    vis_hide = client.post("/api/admin/cars/1/SBA-1000-A/visibility", json={"hidden": True})
    assert vis_hide.status_code == 200
    assert vis_hide.json()["hidden"] is True

    bulk_del = client.post("/api/admin/cars/bulk-delete", json={"items": [{"user_id": 1, "car_id": "SBA-1000-A"}]})
    assert bulk_del.status_code == 200
    assert bulk_del.json()["deleted_count"] == 1

    # 7. Admin can delete non-admin User (#2), but cannot delete Admin (#1)
    assert client.delete("/api/admin/users/1").status_code == 400
    assert client.delete("/api/admin/users/2").status_code == 200


def test_email_otp_account_activation_flow(tmp_path: Path, monkeypatch) -> None:
    """Verify SMTP-backed 6-digit OTP activation blocks login until verified and activates upon valid OTP."""
    import re
    import smtplib

    sent_messages: list[str] = []

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self) -> None:
            pass

        def starttls(self) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            pass

        def send_message(self, msg) -> None:
            sent_messages.append(str(msg.get_content()))

    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    client, _, _, _ = _setup_review_fixture(tmp_path)

    # 1. Register Admin (#1) and enable Email OTP Activation + SMTP settings
    client.post(
        "/api/profile/register",
        json={"email": "admin@forestwheel.com", "password": "admin-pass", "confirm_password": "admin-pass"},
    )
    smtp_resp = client.post(
        "/api/admin/smtp-config",
        json={
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "noreply@forestwheel.com",
            "smtp_password": "smtp-secret-password",
            "smtp_from_email": "noreply@forestwheel.com",
            "require_email_activation": True,
        },
    )
    assert smtp_resp.status_code == 200
    client.post("/api/profile/logout")

    # 2. New user registers -> requires_activation=True, OTP emailed, not logged in yet
    reg2 = client.post(
        "/api/profile/register",
        json={"email": "newdealer@sgcars.com", "password": "dealer-pass", "confirm_password": "dealer-pass"},
    )
    assert reg2.status_code == 200
    reg2_data = reg2.json()
    assert reg2_data["requires_activation"] is True
    assert reg2_data["profile"]["is_logged_in"] is False
    assert len(sent_messages) == 1

    match = re.search(r"\b(\d{6})\b", sent_messages[0])
    assert match is not None
    otp_code = match.group(1)

    # 3. Attempting to log in before OTP verification is blocked with 403 requires_activation
    blocked_login = client.post(
        "/api/profile/login",
        json={"email": "newdealer@sgcars.com", "password": "dealer-pass"},
    )
    assert blocked_login.status_code == 403
    assert blocked_login.json()["requires_activation"] is True

    # 3b. Admin can resend OTP for pending User #2 via /api/admin/users/2/resend-otp
    client.post(
        "/api/profile/login",
        json={"email": "admin@forestwheel.com", "password": "admin-pass"},
    )
    adm_resend = client.post("/api/admin/users/2/resend-otp")
    assert adm_resend.status_code == 200
    assert len(sent_messages) == 2
    match2 = re.search(r"\b(\d{6})\b", sent_messages[1])
    assert match2 is not None
    otp_code = match2.group(1)
    client.post("/api/profile/logout")

    # 4. Wrong OTP fails with 400; valid OTP activates and signs in
    bad_otp = client.post(
        "/api/profile/verify-otp",
        json={"email": "newdealer@sgcars.com", "otp": "000000" if otp_code != "000000" else "999999"},
    )
    assert bad_otp.status_code == 400

    good_otp = client.post(
        "/api/profile/verify-otp",
        json={"email": "newdealer@sgcars.com", "otp": otp_code},
    )
    assert good_otp.status_code == 200
    assert good_otp.json()["profile"]["is_logged_in"] is True
    assert good_otp.json()["profile"]["email"] == "newdealer@sgcars.com"












