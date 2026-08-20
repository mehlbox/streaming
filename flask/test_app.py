import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "test-secret-key-that-is-long-enough-for-flask")

import app as streaming_app
import scaleway as scaleway_module
from itsdangerous import TimestampSigner, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException


class SatelliteAssignmentTests(unittest.TestCase):
    def make_scaleway_manager(self, totals_path: str) -> scaleway_module.ScalewayManager:
        config = scaleway_module.ScalewayConfig(
            api_base_url="https://api.scaleway.com",
            access_key="access",
            secret_key="secret",
            default_organization_id="org",
            default_project_id="project",
            default_zone="fr-par-1",
            default_commercial_type="DEV1-S",
            default_image="ubuntu_noble",
            default_root_volume_type="l_ssd",
            default_root_volume_size_gb=10,
            server_name_prefix="instance",
            manage_token="manage-token",
            server_limit=10,
            allowed_zones=("fr-par-1",),
            managed_tags=("streaming-satellite",),
            satellite_bootstrap_dir="/tmp",
            streaming_host="example.com",
            public_origin_url="https://example.com",
            satellite_api_key="sat-api-key",
            satellite_bootstrap_token="bootstrap-token",
            cost_totals_path=totals_path,
        )
        return scaleway_module.ScalewayManager(
            config=config,
            connect_db=lambda: sqlite3.connect(":memory:"),
            init_db=lambda: None,
            shorten=lambda value, limit: str(value or "")[:limit],
            normalize_ip_address=lambda value: str(value or "").strip(),
            request_external_base_url=lambda: "https://example.com",
        )

    def test_local_hls_viewer_count_ignores_internal_probe_cookie(self):
        now = 100.0
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("95.0|real-viewer|-|-|0\n")
            handle.write(f"96.0|{streaming_app.HLS_STATUS_PROBE_VIEWER_ID}|-|-|0\n")
            handle.write("97.0|real-viewer|-|-|0\n")
            log_path = handle.name
        self.addCleanup(lambda: os.path.exists(log_path) and os.unlink(log_path))

        with patch.object(streaming_app, "HLS_ACCESS_LOG", log_path), \
             patch.object(streaming_app, "HLS_VIEWER_WINDOW", 15):
            self.assertEqual(streaming_app.local_hls_viewer_count(now), 1)

    def test_weighted_selection_uses_capacity_score(self):
        rows = [
            (10.0, {"url": "https://node1.example.com/hls"}),
            (30.0, {"url": "https://node2.example.com/hls"}),
        ]

        with patch.object(streaming_app.random, "uniform", return_value=25.0):
            selected = streaming_app.select_weighted_satellite(rows)

        self.assertEqual(selected["url"], "https://node2.example.com/hls")

    def test_weighted_selection_ignores_full_satellites(self):
        rows = [
            (0.0, {"url": "https://full.example.com/hls"}),
            (5.0, {"url": "https://ready.example.com/hls"}),
        ]

        with patch.object(streaming_app.random, "uniform", return_value=0.0):
            selected = streaming_app.select_weighted_satellite(rows)

        self.assertEqual(selected["url"], "https://ready.example.com/hls")

    def test_manifest_probe_uses_configured_stream_name(self):
        with patch.object(streaming_app, "STREAM_NAME", "event"):
            url = streaming_app.satellite_manifest_url("https://node1.example.com/hls")

        self.assertEqual(url, "https://node1.example.com/hls/event.m3u8")

    def test_scaleway_server_type_bandwidth_uses_catalog(self):
        self.assertEqual(scaleway_module.server_type_bandwidth_mbps("DEV1-S"), 200.0)

    def test_scaleway_server_type_bandwidth_returns_zero_for_unknown_type(self):
        self.assertEqual(scaleway_module.server_type_bandwidth_mbps("UNKNOWN"), 0.0)

    def test_render_cloud_init_injects_designed_bandwidth(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = self.make_scaleway_manager(os.path.join(temp_dir, "scaleway-costs.json"))

            text = manager.render_cloud_init("DEV1-S")

        self.assertIn('SATELLITE_DESIGNED_BANDWIDTH_MBPS="200"', text)
        self.assertIn("export SATELLITE_DESIGNED_BANDWIDTH_MBPS", text)

    def test_render_cloud_init_defaults_bandwidth_to_zero_when_type_unknown(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = self.make_scaleway_manager(os.path.join(temp_dir, "scaleway-costs.json"))

            text = manager.render_cloud_init()

        self.assertIn('SATELLITE_DESIGNED_BANDWIDTH_MBPS="0"', text)

    def test_scaleway_hourly_pricing_includes_ipv4_and_storage(self):
        pricing = scaleway_module.server_price_details(
            "DEV1-S",
            public_ip="51.15.0.1",
            fallback_volume_type="l_ssd",
            fallback_size_gb=10,
        )

        self.assertEqual(pricing["base_price_hour"], "€0.00898/hour")
        self.assertEqual(pricing["ipv4_price_hour"], "€0.005/hour")
        self.assertEqual(pricing["storage_price_hour"], "€0.00049/hour")
        self.assertEqual(pricing["total_price_hour"], "€0.01447/hour")

    def test_scaleway_available_server_types_only_include_local_storage_types(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = self.make_scaleway_manager(os.path.join(temp_dir, "scaleway-costs.json"))

            server_types = manager.available_server_types()

        self.assertEqual([item["name"] for item in server_types], [
            "STARDUST1-S",
            "DEV1-S",
            "DEV1-M",
            "DEV1-L",
            "DEV1-XL",
        ])
        self.assertTrue(all("root_volume_type" not in item for item in server_types))
        self.assertTrue(all("storage" not in item for item in server_types))
        self.assertTrue(all("vcpu_type" not in item for item in server_types))

    def test_scaleway_server_type_names_exclude_block_only_types(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = self.make_scaleway_manager(os.path.join(temp_dir, "scaleway-costs.json"))

            server_type_names = manager.server_type_names()

        self.assertIn("DEV1-S", server_type_names)
        self.assertNotIn("PLAY2-PICO", server_type_names)

    def test_scaleway_from_env_falls_back_to_local_storage_default_type(self):
        with patch.dict(os.environ, {"SCW_DEFAULT_COMMERCIAL_TYPE": "PLAY2-PICO"}, clear=False):
            config = scaleway_module.ScalewayConfig.from_env(
                streaming_host="example.com",
                public_origin_url="https://example.com",
                satellite_api_key="sat-api-key",
                satellite_bootstrap_token="bootstrap-token",
                state_db_path="/tmp/state.db",
            )

        self.assertEqual(config.default_commercial_type, "STARDUST1-S")

    def test_scaleway_persistent_totals_are_stored_in_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            totals_path = os.path.join(temp_dir, "scaleway-costs.json")
            manager = self.make_scaleway_manager(totals_path)

            with patch.object(scaleway_module.time, "time", return_value=10_000.0):
                manager.record_pricing_snapshot(
                    {
                        "id": "srv-1",
                        "name": "instance1",
                        "commercial_type": "DEV1-S",
                        "zone": "fr-par-1",
                        "created_at": 10_000.0,
                        "state": "running",
                        "storage_kind": "Local Storage",
                        "storage_size_gb": 10.0,
                        "storage_size_label": "10 GB",
                        "base_price_hour_eur": 0.00898,
                        "ipv4_price_hour_eur": 0.005,
                        "storage_price_hour_eur": 0.00049,
                        "total_price_hour_eur": 0.01447,
                    }
                )
            with patch.object(scaleway_module.time, "time", return_value=13_600.0):
                manager.record_pricing_snapshot(
                    {
                        "id": "srv-2",
                        "name": "instance2",
                        "commercial_type": "DEV1-M",
                        "zone": "fr-par-1",
                        "created_at": 13_600.0,
                        "state": "running",
                        "storage_kind": "Local Storage",
                        "storage_size_gb": 10.0,
                        "storage_size_label": "10 GB",
                        "base_price_hour_eur": 0.0202,
                        "ipv4_price_hour_eur": 0.005,
                        "storage_price_hour_eur": 0.00049,
                        "total_price_hour_eur": 0.02569,
                    }
                )
            with patch.object(scaleway_module.time, "time", return_value=17_200.0):
                totals = manager.pricing_summary([])
                payload = manager._load_pricing_totals(reference_time=17_200.0)

        self.assertEqual(totals["current_total_rate_hour"], "€0/hour")
        self.assertEqual(totals["overall_billed_cost"], "€0.05463")
        self.assertEqual(totals["persisted_instance_count"], 2)
        self.assertIn("srv-1", payload["instances"])
        self.assertIn("srv-2", payload["instances"])

    def test_scaleway_pricing_summary_backfills_existing_managed_servers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            totals_path = os.path.join(temp_dir, "scaleway-costs.json")
            manager = self.make_scaleway_manager(totals_path)

            with patch.object(scaleway_module.time, "time", return_value=13_600.0):
                totals = manager.pricing_summary(
                    [
                        {
                            "id": "srv-existing",
                            "name": "instance-existing",
                            "zone": "fr-par-1",
                            "created_at": 10_000.0,
                            "managed": True,
                            "state": "running",
                            "commercial_type": "DEV1-S",
                            "storage_kind": "Local Storage",
                            "storage_size_gb": 10.0,
                            "storage_size_label": "10 GB",
                            "base_price_hour_eur": 0.00898,
                            "ipv4_price_hour_eur": 0.005,
                            "storage_price_hour_eur": 0.00049,
                            "total_price_hour_eur": 0.01447,
                        }
                    ]
                )
                payload = manager._load_pricing_totals(reference_time=13_600.0)

        self.assertEqual(totals["current_total_rate_hour"], "€0.01447/hour")
        self.assertEqual(totals["overall_billed_cost"], "€0.01447")
        self.assertEqual(totals["persisted_instance_count"], 1)
        self.assertIn("srv-existing", payload["instances"])

    def test_scaleway_billed_cost_keeps_one_hour_minimum_for_short_compute_runs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            totals_path = os.path.join(temp_dir, "scaleway-costs.json")
            manager = self.make_scaleway_manager(totals_path)

            with patch.object(scaleway_module.time, "time", return_value=10_000.0):
                manager.record_pricing_snapshot(
                    {
                        "id": "srv-1",
                        "name": "instance1",
                        "commercial_type": "DEV1-S",
                        "zone": "fr-par-1",
                        "created_at": 10_000.0,
                        "state": "running",
                        "storage_kind": "Local Storage",
                        "storage_size_gb": 10.0,
                        "storage_size_label": "10 GB",
                        "base_price_hour_eur": 0.00898,
                        "ipv4_price_hour_eur": 0.005,
                        "storage_price_hour_eur": 0.00049,
                        "total_price_hour_eur": 0.01447,
                    }
                )
            with patch.object(scaleway_module.time, "time", return_value=11_200.0):
                totals = manager.pricing_summary(
                    [
                        {
                            "id": "srv-1",
                            "name": "instance1",
                            "zone": "fr-par-1",
                            "created_at": 10_000.0,
                            "managed": True,
                            "state": "stopped",
                            "commercial_type": "DEV1-S",
                            "storage_kind": "Local Storage",
                            "storage_size_gb": 10.0,
                            "storage_size_label": "10 GB",
                            "base_price_hour_eur": 0.00898,
                            "ipv4_price_hour_eur": 0.005,
                            "storage_price_hour_eur": 0.00049,
                            "total_price_hour_eur": 0.01447,
                        }
                    ]
                )

        self.assertEqual(totals["current_total_rate_hour"], "€0.00549/hour")
        self.assertEqual(totals["overall_billed_cost"], "€0.01081")

    def test_scaleway_billed_cost_stops_after_server_deletion(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            totals_path = os.path.join(temp_dir, "scaleway-costs.json")
            manager = self.make_scaleway_manager(totals_path)

            with patch.object(scaleway_module.time, "time", return_value=10_000.0):
                manager.record_pricing_snapshot(
                    {
                        "id": "srv-1",
                        "name": "instance1",
                        "commercial_type": "DEV1-S",
                        "zone": "fr-par-1",
                        "created_at": 10_000.0,
                        "state": "running",
                        "storage_kind": "Local Storage",
                        "storage_size_gb": 10.0,
                        "storage_size_label": "10 GB",
                        "base_price_hour_eur": 0.00898,
                        "ipv4_price_hour_eur": 0.005,
                        "storage_price_hour_eur": 0.00049,
                        "total_price_hour_eur": 0.01447,
                    }
                )
            with patch.object(scaleway_module.time, "time", return_value=11_200.0):
                manager.pricing_summary(
                    [
                        {
                            "id": "srv-1",
                            "name": "instance1",
                            "zone": "fr-par-1",
                            "created_at": 10_000.0,
                            "managed": True,
                            "state": "stopped",
                            "commercial_type": "DEV1-S",
                            "storage_kind": "Local Storage",
                            "storage_size_gb": 10.0,
                            "storage_size_label": "10 GB",
                            "base_price_hour_eur": 0.00898,
                            "ipv4_price_hour_eur": 0.005,
                            "storage_price_hour_eur": 0.00049,
                            "total_price_hour_eur": 0.01447,
                        }
                    ]
                )
            manager.finalize_pricing_snapshot("srv-1", deleted_at=11_200.0)
            with patch.object(scaleway_module.time, "time", return_value=11_800.0):
                totals = manager.pricing_summary([])

        self.assertEqual(totals["overall_billed_cost"], "€0.01081")

    def test_effective_local_viewer_count_prefers_local_satellite_row(self):
        with patch.object(streaming_app, "local_satellite_viewer_count", return_value=(4, True)), \
             patch.object(streaming_app, "local_stream_viewer_count", return_value=(6, True)):
            count, observed = streaming_app.effective_local_viewer_count()

        self.assertEqual(count, 4)
        self.assertTrue(observed)

    def test_effective_local_viewer_count_falls_back_to_stream_count(self):
        with patch.object(streaming_app, "local_satellite_viewer_count", return_value=(0, False)), \
             patch.object(streaming_app, "local_stream_viewer_count", return_value=(6, True)):
            count, observed = streaming_app.effective_local_viewer_count()

        self.assertEqual(count, 6)
        self.assertTrue(observed)

    def test_build_state_snapshot_uses_cluster_total_for_status_total(self):
        with patch.object(streaming_app, "is_live", return_value=True), \
             patch.object(streaming_app, "is_audio_live", return_value=False), \
             patch.object(streaming_app, "total_viewer_count", return_value=9):
            snapshot = streaming_app.build_state_snapshot(local_count=4, local_observed=True)

        self.assertEqual(snapshot["count"], 9)
        self.assertEqual(snapshot["local_count"], 4)
        self.assertNotIn("cluster_count", snapshot)

    def test_build_state_snapshot_uses_cluster_total_without_local_observation(self):
        with patch.object(streaming_app, "is_live", return_value=True), \
             patch.object(streaming_app, "is_audio_live", return_value=False), \
             patch.object(streaming_app, "total_viewer_count", return_value=7):
            snapshot = streaming_app.build_state_snapshot(local_count=5, local_observed=False)

        self.assertEqual(snapshot["count"], 7)
        self.assertEqual(snapshot["local_count"], 0)
        self.assertNotIn("cluster_count", snapshot)

    def test_delete_replaced_satellite_rows_removes_matching_name_or_url(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE satellites(id TEXT, name TEXT, url TEXT)")
        conn.executemany(
            "INSERT INTO satellites(id, name, url) VALUES(?, ?, ?)",
            [
                ("same-name", "node1", "https://old.example.com/hls"),
                ("same-url", "node2", "https://node1.example.com/hls"),
                ("other", "node3", "https://node3.example.com/hls"),
            ],
        )

        deleted = streaming_app.delete_replaced_satellite_rows(
            conn,
            "node1",
            "https://node1.example.com/hls",
        )

        self.assertEqual(deleted, 2)
        self.assertEqual(
            conn.execute("SELECT id FROM satellites ORDER BY id").fetchall(),
            [("other",)],
        )


class CustomPageTestBase(unittest.TestCase):
    """Gemeinsame Basis fuer die Tests der Custom-Startseite.

    Legt ein temporaeres Asset-Verzeichnis an, patcht die Modulglobals von
    app.py darauf und stellt einen Flask-Test-Client bereit."""

    # Marker aus templates/index.html -- taucht nur in der Standardseite auf.
    INDEX_MARKER = "Zum Hauptinhalt springen"
    # Marker aus templates/admin.html bzw. admin_login.html.
    ADMIN_MARKER = 'id="stats-section"'
    ADMIN_LOGIN_MARKER = 'name="token"'

    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root_dir = Path(temp_dir.name)
        # Bewusst ein Unterverzeichnis: so faellt in den Traversal-Tests sofort
        # auf, wenn eine Datei ausserhalb des Asset-Verzeichnisses landet.
        self.assets_dir = self.root_dir / "custom"
        self.assets_dir.mkdir()
        self.examples_dir = self.root_dir / "examples"
        self.examples_dir.mkdir()
        self.patch_app(
            CUSTOM_ASSETS_DIR=self.assets_dir,
            CUSTOM_EXAMPLES_DIR=self.examples_dir,
        )
        self.client = streaming_app.app.test_client()

    def patch_app(self, **values):
        """Patcht Modulglobals von app.py fuer die Dauer eines Tests."""
        for name, value in values.items():
            patcher = patch.object(streaming_app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def login_admin(self, token="test-admin-token"):
        """Meldet den Test-Client als Admin an (siehe require_admin())."""
        self.patch_app(ADMIN_TOKEN=token)
        with self.client.session_transaction() as flask_session:
            flask_session["admin_authenticated"] = True

    def write_asset(self, filename, text):
        (self.assets_dir / filename).write_text(text, encoding="utf-8")

    def set_enabled(self, enabled):
        """Schreibt die config.json mit dem Aktiv-Schalter."""
        (self.assets_dir / "config.json").write_text(
            json.dumps({"enabled": bool(enabled)}), encoding="utf-8"
        )

    def activate_custom_page(self, html):
        self.write_asset("custom.html", html)
        self.set_enabled(True)

    def stored_files(self):
        """Alle Dateien unterhalb des temporaeren Wurzelverzeichnisses."""
        return sorted(
            str(path.relative_to(self.root_dir))
            for path in self.root_dir.rglob("*")
            if path.is_file()
        )


class CustomPlaceholderRenderTests(CustomPageTestBase):
    """Die Platzhalter werden vollstaendig und mit den richtigen Werten
    ersetzt."""

    # Nutzt jeden im Kontrakt festgelegten Platzhalter genau einmal.
    FULL_PAGE = "\n".join(
        [
            "<!doctype html>",
            '<html lang="de">',
            "<head>",
            "<title>{{PAGE_TITLE}}</title>",
            "{{STREAM_HEAD}}",
            "{{BASE_CSS}}",
            "</head>",
            "<body {{STREAM_BODY_ATTRS}}>",
            "<h1>{{SITE_TITLE}}</h1>",
            "<p>{{SITE_SUBTITLE}}</p>",
            '<img src="{{LOGO_URL}}" alt="{{LOGO_ALT}}" />',
            "{{STREAM_PLAYER}}",
            "{{STREAM_STATUS}}",
            "{{STREAM_SCHEDULE}}",
            '<footer><a href="{{FOOTER_URL}}">{{FOOTER_TEXT}}</a>',
            "<span>{{FOOTER_TAGLINE}}</span></footer>",
            "{{STREAM_SCRIPTS}}",
            "</body>",
            "</html>",
        ]
    )

    def render_full_page(self):
        self.patch_app(
            STREAM_NAME="live",
            AUDIO_HLS_URL="/hls/audio-marker.m3u8",
            AUDIO_ONLY=False,
            LOCAL_SATELLITE_NAME="knoten-marker",
            SITE_TITLE="Titel-Marker",
            SITE_SUBTITLE="Untertitel-Marker",
            PAGE_TITLE="Seitentitel-Marker",
            LOGO_URL="https://example.com/logo-marker.svg",
            LOGO_ALT="Logo-Marker",
            FOOTER_TEXT="Fusszeilen-Marker",
            FOOTER_URL="https://example.com/impressum-marker",
            FOOTER_TAGLINE="Tagline-Marker",
            SCHEDULE_BASE_URL="https://example.com/daten",
            SCHEDULE_NAME="programm-marker",
        )
        self.activate_custom_page(self.FULL_PAGE)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        return response

    def test_custom_page_leaves_no_placeholder_behind(self):
        body = self.render_full_page().get_data(as_text=True)

        for name in streaming_app.CUSTOM_PLACEHOLDER_NAMES:
            self.assertNotIn("{{%s}}" % name, body)

    def test_custom_page_inserts_text_placeholder_values(self):
        body = self.render_full_page().get_data(as_text=True)

        self.assertIn("<title>Seitentitel-Marker</title>", body)
        self.assertIn("<h1>Titel-Marker</h1>", body)
        self.assertIn("<p>Untertitel-Marker</p>", body)
        self.assertIn('src="https://example.com/logo-marker.svg"', body)
        self.assertIn('alt="Logo-Marker"', body)
        self.assertIn('href="https://example.com/impressum-marker"', body)
        self.assertIn("Fusszeilen-Marker", body)
        self.assertIn("Tagline-Marker", body)

    def test_custom_page_body_attrs_match_player_contract(self):
        body = self.render_full_page().get_data(as_text=True)

        for attribute in [
            'data-hls-url="/hls/live.m3u8"',
            'data-audio-hls-url="/hls/audio-marker.m3u8"',
            'data-audio-only="0"',
            'data-local-node-name="knoten-marker"',
            'data-status-url="/status"',
            'data-audio-status-url="/audio-status"',
            'data-client-log-url="/client-log"',
            'data-debug="0"',
            'data-schedule-base-url="https://example.com/daten"',
        ]:
            self.assertIn(attribute, body)

    def test_custom_page_never_switches_app_js_into_admin_mode(self):
        # Mit data-admin startet der Player in app.js nicht.
        body = self.render_full_page().get_data(as_text=True)

        self.assertNotIn("data-admin", body)

    def test_custom_page_contains_all_player_element_ids(self):
        body = self.render_full_page().get_data(as_text=True)

        for element_id in [
            "player",
            "video",
            "audio",
            "offline",
            "offline-title",
            "offline-sub",
            "unmute",
            "audio-controls",
            "audio-toggle",
            "audio-only",
            "status",
            "clients",
            "node-name",
            "debug-panel",
            "schedule",
            "schedule-card",
            "schedule-empty",
        ]:
            self.assertIn('id="%s"' % element_id, body)

    def test_custom_page_keeps_script_order(self):
        body = self.render_full_page().get_data(as_text=True)

        hls_index = body.find("hls.min.js")
        app_index = body.find("js/app.js")
        custom_index = body.find("/custom/script.js")

        self.assertNotEqual(hls_index, -1)
        self.assertNotEqual(app_index, -1)
        self.assertNotEqual(custom_index, -1)
        # custom.js muss nach app.js kommen, sonst fehlt ihm der Player-Kontext.
        self.assertLess(hls_index, app_index)
        self.assertLess(app_index, custom_index)

    def test_custom_page_links_base_and_custom_stylesheets(self):
        body = self.render_full_page().get_data(as_text=True)

        self.assertIn("css/style.css", body)
        self.assertIn("css/theme.css", body)
        self.assertIn("/custom/style.css", body)

    def test_custom_page_escapes_text_placeholder_values(self):
        self.patch_app(SITE_TITLE="<script>alert(1)</script>")
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}><h1>{{SITE_TITLE}}</h1>"
            "{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        body = self.client.get("/").get_data(as_text=True)

        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_custom_page_omits_schedule_card_without_schedule_base_url(self):
        self.patch_app(SCHEDULE_BASE_URL="")
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCHEDULE}}"
            "{{STREAM_SCRIPTS}}</body>"
        )

        body = self.client.get("/").get_data(as_text=True)

        self.assertNotIn('id="schedule-card"', body)
        self.assertNotIn("{{STREAM_SCHEDULE}}", body)

    def test_custom_page_sets_viewer_cookie_like_render_index(self):
        # Ohne dieses Cookie zaehlt local_hls_viewer_count() keinen Zuschauer.
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "%s=" % streaming_app.HLS_VIEWER_COOKIE,
            response.headers.get("Set-Cookie", ""),
        )

    def test_custom_page_is_served_as_html(self):
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        response = self.client.get("/")

        self.assertEqual(response.headers["Content-Type"], "text/html; charset=utf-8")

    def test_build_custom_placeholders_provides_every_placeholder(self):
        with streaming_app.app.test_request_context("/"):
            placeholders = streaming_app.build_custom_placeholders(
                streaming_app.render_page_context(False)
            )

        self.assertEqual(
            sorted(placeholders),
            sorted(streaming_app.CUSTOM_PLACEHOLDER_NAMES),
        )


class CustomTemplateInjectionTests(CustomPageTestBase):
    """Wichtigster Test: die Custom-Seite wird NIE als Jinja-Template
    ausgewertet (Schutz vor Server Side Template Injection)."""

    # Bewusst gefaehrliche Jinja-Konstrukte, inklusive Sandbox-Ausbruch.
    JINJA_PAYLOAD = "\n".join(
        [
            "{{ config }}",
            "{{ config['SECRET_KEY'] }}",
            "{{ config.SECRET_KEY }}",
            "{{ 7 * 7 }}",
            "{% for item in range(3) %}<span>{{ item }}</span>{% endfor %}",
            "{% if 1 == 1 %}JINJA-AUSGEWERTET{% endif %}",
            "{{ self.__init__.__globals__ }}",
            "{{ ''.__class__.__mro__[1].__subclasses__() }}",
            "{{ url_for('static', filename='js/app.js') }}",
            "{{ request.environ }}",
            "{# Kommentar #}",
            "{%- set x = 1 -%}",
        ]
    )
    BEGIN_MARKER = "<!--BEGIN-PAYLOAD-->"
    END_MARKER = "<!--END-PAYLOAD-->"

    def payload_page(self):
        return (
            "<body {{STREAM_BODY_ATTRS}}>"
            + self.BEGIN_MARKER
            + self.JINJA_PAYLOAD
            + self.END_MARKER
            + "{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

    def extract_payload(self, body):
        start = body.find(self.BEGIN_MARKER)
        end = body.find(self.END_MARKER)
        self.assertNotEqual(start, -1, "Startmarker fehlt in der Antwort")
        self.assertNotEqual(end, -1, "Endmarker fehlt in der Antwort")
        return body[start + len(self.BEGIN_MARKER):end]

    def test_jinja_syntax_is_passed_through_literally(self):
        self.activate_custom_page(self.payload_page())

        response = self.client.get("/")
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        # Byte-genau identisch -> es wurde nichts ausgewertet oder entfernt.
        self.assertEqual(self.extract_payload(body), self.JINJA_PAYLOAD)

    def test_jinja_expressions_are_not_evaluated(self):
        self.activate_custom_page(self.payload_page())

        body = self.client.get("/").get_data(as_text=True)
        payload = self.extract_payload(body)

        # {{ 7 * 7 }} wurde nicht gerechnet.
        self.assertIn("{{ 7 * 7 }}", payload)
        self.assertNotIn("49", payload)
        # {% for %} wurde nicht ausgefuehrt.
        self.assertNotIn("<span>0</span>", body)
        self.assertNotIn("TemplateSyntaxError", body)
        # Der Text steht weiterhin in seinem unausgewerteten {% if %}-Block.
        self.assertIn("{% if 1 == 1 %}JINJA-AUSGEWERTET{% endif %}", payload)
        self.assertEqual(body.count("JINJA-AUSGEWERTET"), 1)
        self.assertIn("{# Kommentar #}", payload)

    def test_secret_key_is_never_leaked_through_custom_page(self):
        self.activate_custom_page(self.payload_page())

        body = self.client.get("/").get_data(as_text=True)

        self.assertNotIn(streaming_app.app.config["SECRET_KEY"], body)

    def test_broken_jinja_syntax_does_not_raise(self):
        # Unbalancierte Bloecke wuerden Jinja sofort sprengen.
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{% for %}{{ unclosed "
            "{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("{% for %}", response.get_data(as_text=True))

    def test_render_custom_page_does_not_use_the_template_engine(self):
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{ config }}{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        with patch.object(streaming_app, "render_template") as render_template_mock:
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        render_template_mock.assert_not_called()

    def test_unknown_placeholder_names_stay_untouched(self):
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{UNBEKANNT}}{{ SITE_TITLE }}"
            "{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
        )

        body = self.client.get("/").get_data(as_text=True)

        self.assertIn("{{UNBEKANNT}}", body)
        # Nur die exakte Schreibweise ohne Leerzeichen wird ersetzt.
        self.assertIn("{{ SITE_TITLE }}", body)


class CustomRequiredPlaceholderTests(CustomPageTestBase):
    """missing_required_placeholders() erkennt fehlende Pflicht-Platzhalter."""

    def test_all_required_placeholders_are_reported_as_missing(self):
        missing = streaming_app.missing_required_placeholders("<body>nichts</body>")

        self.assertEqual(
            missing,
            ["{{%s}}" % name for name in streaming_app.CUSTOM_REQUIRED_PLACEHOLDERS],
        )

    def test_complete_page_reports_no_missing_placeholder(self):
        html = "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"

        self.assertEqual(streaming_app.missing_required_placeholders(html), [])

    def test_single_missing_placeholder_is_reported(self):
        html = "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}</body>"

        self.assertEqual(
            streaming_app.missing_required_placeholders(html), ["{{STREAM_SCRIPTS}}"]
        )

    def test_optional_placeholders_are_not_required(self):
        html = "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"

        self.assertNotIn("{{STREAM_STATUS}}", streaming_app.missing_required_placeholders(html))
        self.assertNotIn("{{BASE_CSS}}", streaming_app.missing_required_placeholders(html))

    def test_upload_without_required_placeholders_warns_instead_of_failing(self):
        self.login_admin()

        response = self.client.put(
            "/api/custom/html",
            data="<body>ohne Player</body>".encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

        # Kein harter Fehler: die Datei wird gespeichert, der Admin gewarnt.
        self.assertEqual(response.status_code, 200)
        self.assertTrue((self.assets_dir / "custom.html").is_file())
        warnings = " ".join(response.get_json()["warnings"])
        for name in streaming_app.CUSTOM_REQUIRED_PLACEHOLDERS:
            self.assertIn("{{%s}}" % name, warnings)

    def test_status_reports_no_warning_for_complete_page(self):
        self.login_admin()
        self.write_asset(
            "custom.html",
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>",
        )

        payload = self.client.get("/api/custom").get_json()

        self.assertEqual(payload["warnings"], [])
        self.assertTrue(payload["files"]["html"]["exists"])
        self.assertGreater(payload["files"]["html"]["size"], 0)


class CustomAssetKindTests(CustomPageTestBase):
    """Die kind-Whitelist verhindert Path-Traversal und fremde Schreibziele."""

    # Ungueltige Werte inklusive Traversal-Versuchen.
    INVALID_KINDS = [
        "config",
        "json",
        "HTML",
        "htm",
        "",
        "..",
        "../x",
        "a/b",
        "html/../../evil",
        "%2e%2e%2fevil",
        "..%2Fevil",
        "....//evil",
        "/etc/passwd",
        "custom.html",
    ]

    def test_asset_paths_stay_inside_the_asset_directory(self):
        for kind in streaming_app.CUSTOM_ASSET_FILES:
            path = streaming_app.custom_asset_path(kind)

            self.assertEqual(path.parent, self.assets_dir)
            self.assertEqual(path, path.resolve())

    def test_custom_asset_path_rejects_unknown_kind(self):
        for kind in ["../x", "config", "unbekannt"]:
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    streaming_app.custom_asset_path(kind)

    def test_require_custom_kind_accepts_only_the_whitelist(self):
        with streaming_app.app.test_request_context("/"):
            for kind in streaming_app.CUSTOM_ASSET_FILES:
                self.assertEqual(streaming_app.require_custom_kind(kind), kind)
            for kind in ["../x", "config", "HTML"]:
                with self.subTest(kind=kind):
                    with self.assertRaises(HTTPException) as caught:
                        streaming_app.require_custom_kind(kind)
                    self.assertEqual(caught.exception.code, 404)

    def test_invalid_kinds_write_nothing_outside_the_directory(self):
        self.login_admin()
        # Ausgangszustand: nur die erlaubten Dateien liegen im Verzeichnis.
        self.write_asset("custom.html", "ORIGINAL")
        before = self.stored_files()

        for kind in self.INVALID_KINDS:
            with self.subTest(kind=kind):
                response = self.client.put(
                    "/api/custom/%s" % kind,
                    data=b"BOESE",
                    content_type="text/plain; charset=utf-8",
                )
                self.assertGreaterEqual(response.status_code, 400)

        self.assertEqual(self.stored_files(), before)
        self.assertEqual((self.assets_dir / "custom.html").read_text(encoding="utf-8"), "ORIGINAL")

    def test_invalid_kinds_cannot_be_read_or_deleted(self):
        self.login_admin()
        self.write_asset("custom.html", "ORIGINAL")

        for kind in self.INVALID_KINDS:
            with self.subTest(kind=kind):
                self.assertGreaterEqual(self.client.get("/api/custom/%s" % kind).status_code, 400)
                self.assertGreaterEqual(
                    self.client.delete("/api/custom/%s" % kind).status_code, 400
                )

        self.assertEqual((self.assets_dir / "custom.html").read_text(encoding="utf-8"), "ORIGINAL")

    def test_valid_kinds_write_exactly_their_own_file(self):
        self.login_admin()

        for kind, filename in streaming_app.CUSTOM_ASSET_FILES.items():
            with self.subTest(kind=kind):
                response = self.client.put(
                    "/api/custom/%s" % kind,
                    data=("INHALT-%s" % kind).encode("utf-8"),
                    content_type="text/plain; charset=utf-8",
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    (self.assets_dir / filename).read_text(encoding="utf-8"),
                    "INHALT-%s" % kind,
                )

        self.assertEqual(
            self.stored_files(),
            sorted("custom/%s" % name for name in streaming_app.CUSTOM_ASSET_FILES.values()),
        )

    def test_example_download_rejects_traversal_and_unknown_names(self):
        self.login_admin()
        (self.examples_dir / "beispiel.html").write_text("<html></html>", encoding="utf-8")
        secret = self.root_dir / "geheim.txt"
        secret.write_text("GEHEIM", encoding="utf-8")

        for name in ["../geheim.txt", "..%2Fgeheim.txt", "geheim.txt", "unbekannt.html", ".."]:
            with self.subTest(name=name):
                response = self.client.get("/api/custom/examples/%s" % name)
                self.assertGreaterEqual(response.status_code, 400)
                self.assertNotIn("GEHEIM", response.get_data(as_text=True))

        response = self.client.get("/api/custom/examples/beispiel.html")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "<html></html>")


class CustomUploadLimitTests(CustomPageTestBase):
    """Groessenlimit und UTF-8-Pflicht beim Upload."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.patch_app(CUSTOM_MAX_UPLOAD_BYTES=128)

    def test_upload_at_the_limit_is_accepted(self):
        payload = ("ü" * 64).encode("utf-8")  # exakt 128 Bytes
        self.assertEqual(len(payload), 128)

        response = self.client.put(
            "/api/custom/css", data=payload, content_type="text/plain; charset=utf-8"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual((self.assets_dir / "custom.css").read_text(encoding="utf-8"), "ü" * 64)

    def test_upload_above_the_limit_is_rejected(self):
        self.write_asset("custom.html", "ALT")

        response = self.client.put(
            "/api/custom/html",
            data=b"x" * 129,
            content_type="text/plain; charset=utf-8",
        )

        self.assertEqual(response.status_code, 413)
        # Die vorhandene Datei bleibt unveraendert.
        self.assertEqual((self.assets_dir / "custom.html").read_text(encoding="utf-8"), "ALT")

    def test_limit_counts_bytes_not_characters(self):
        # 65 Zeichen, aber 130 Bytes -> muss abgelehnt werden.
        response = self.client.put(
            "/api/custom/html",
            data=("ü" * 65).encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

        self.assertEqual(response.status_code, 413)
        self.assertFalse((self.assets_dir / "custom.html").exists())

    def test_json_upload_above_the_limit_is_rejected(self):
        response = self.client.put(
            "/api/custom/js",
            data=json.dumps({"content": "x" * 200}).encode("utf-8"),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 413)
        self.assertFalse((self.assets_dir / "custom.js").exists())

    def test_json_upload_below_the_limit_is_stored(self):
        response = self.client.put(
            "/api/custom/js",
            data=json.dumps({"content": "console.log('ok');"}).encode("utf-8"),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (self.assets_dir / "custom.js").read_text(encoding="utf-8"),
            "console.log('ok');",
        )

    def test_upload_with_invalid_encoding_is_rejected_in_german(self):
        response = self.client.put(
            "/api/custom/html",
            data=b"\xff\xfe kein UTF-8",
            content_type="text/plain; charset=utf-8",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("UTF-8", response.get_data(as_text=True))
        self.assertFalse((self.assets_dir / "custom.html").exists())

    def test_oversized_upload_leaves_no_temporary_file(self):
        self.client.put(
            "/api/custom/html",
            data=b"x" * 1024,
            content_type="text/plain; charset=utf-8",
        )

        self.assertEqual(self.stored_files(), [])


class CustomStartPageFallbackTests(CustomPageTestBase):
    """Die Startseite faellt in jedem Fehlerfall auf index.html zurueck."""

    CUSTOM_MARKER = "CUSTOM-SEITE-MARKER"

    def custom_html(self):
        return (
            "<body {{STREAM_BODY_ATTRS}}>%s{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
            % self.CUSTOM_MARKER
        )

    def assert_index_is_served(self, response):
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(self.INDEX_MARKER, body)
        self.assertNotIn(self.CUSTOM_MARKER, body)

    def test_custom_page_is_served_when_enabled(self):
        self.activate_custom_page(self.custom_html())

        body = self.client.get("/").get_data(as_text=True)

        self.assertIn(self.CUSTOM_MARKER, body)
        self.assertNotIn(self.INDEX_MARKER, body)

    def test_index_is_served_when_disabled(self):
        self.write_asset("custom.html", self.custom_html())
        self.set_enabled(False)

        self.assert_index_is_served(self.client.get("/"))

    def test_index_is_served_without_config_file(self):
        self.write_asset("custom.html", self.custom_html())

        self.assert_index_is_served(self.client.get("/"))

    def test_index_is_served_when_html_file_is_missing(self):
        self.set_enabled(True)

        self.assert_index_is_served(self.client.get("/"))
        self.assertFalse(streaming_app.custom_page_active())

    def test_index_is_served_when_html_file_is_not_utf8(self):
        self.set_enabled(True)
        (self.assets_dir / "custom.html").write_bytes(b"\xff\xfe" + self.CUSTOM_MARKER.encode())

        self.assert_index_is_served(self.client.get("/"))

    def test_index_is_served_when_html_file_cannot_be_read(self):
        self.activate_custom_page(self.custom_html())

        with patch.object(
            streaming_app, "read_custom_asset_text", side_effect=OSError("Zugriff verweigert")
        ):
            self.assert_index_is_served(self.client.get("/"))

    def test_index_is_served_when_html_path_is_a_directory(self):
        self.set_enabled(True)
        (self.assets_dir / "custom.html").mkdir()

        self.assert_index_is_served(self.client.get("/"))

    def test_index_is_served_when_asset_directory_is_missing(self):
        self.patch_app(CUSTOM_ASSETS_DIR=self.root_dir / "gibt-es-nicht")

        self.assert_index_is_served(self.client.get("/"))

    def test_broken_config_file_disables_the_custom_page(self):
        self.write_asset("custom.html", self.custom_html())
        self.write_asset("config.json", "{kein json")

        self.assertFalse(streaming_app.custom_page_active())
        self.assert_index_is_served(self.client.get("/"))

    def test_config_with_unexpected_json_type_disables_the_custom_page(self):
        self.write_asset("custom.html", self.custom_html())
        self.write_asset("config.json", "[1, 2, 3]")

        self.assertFalse(streaming_app.custom_page_active())
        self.assert_index_is_served(self.client.get("/"))

    def test_admin_login_stays_reachable_with_a_broken_custom_page(self):
        self.patch_app(ADMIN_TOKEN="test-admin-token")
        self.set_enabled(True)
        (self.assets_dir / "custom.html").write_bytes(b"\xff\xfe kaputt")

        response = self.client.get("/admin")

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.ADMIN_LOGIN_MARKER, response.get_data(as_text=True))

    def test_admin_page_stays_reachable_with_a_broken_custom_page(self):
        self.login_admin()
        self.activate_custom_page(self.custom_html())

        with patch.object(
            streaming_app, "read_custom_asset_text", side_effect=OSError("kaputt")
        ):
            response = self.client.get("/admin")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(self.ADMIN_MARKER, body)
        # Der Admin-Bereich rendert immer admin.html, nie die Custom-Seite.
        self.assertNotIn(self.CUSTOM_MARKER, body)

    def test_index_fallback_still_sets_the_viewer_cookie(self):
        self.set_enabled(True)

        response = self.client.get("/")

        self.assertIn(
            "%s=" % streaming_app.HLS_VIEWER_COOKIE,
            response.headers.get("Set-Cookie", ""),
        )


class CustomAtomicWriteTests(CustomPageTestBase):
    """Schreiben erfolgt atomar: tmp-Datei + os.replace."""

    def test_write_custom_asset_replaces_atomically(self):
        target = self.assets_dir / "custom.html"
        target.write_text("ALT", encoding="utf-8")
        real_replace = os.replace
        calls = []

        def recording_replace(src, dst):
            # Vor dem Umbenennen muss das Ziel noch den alten Inhalt haben.
            calls.append((str(src), str(dst), Path(dst).read_text(encoding="utf-8")))
            real_replace(src, dst)

        with patch.object(streaming_app.os, "replace", side_effect=recording_replace):
            streaming_app.write_custom_asset("html", "NEU" * 100)

        self.assertEqual(len(calls), 1)
        source_path, target_path, previous_content = calls[0]
        self.assertNotEqual(source_path, target_path)
        self.assertTrue(source_path.endswith(".tmp"))
        self.assertEqual(target_path, str(target))
        self.assertEqual(previous_content, "ALT")
        self.assertEqual(target.read_text(encoding="utf-8"), "NEU" * 100)

    def test_failed_write_keeps_the_previous_content(self):
        target = self.assets_dir / "custom.html"
        target.write_text("ALT", encoding="utf-8")

        with patch.object(streaming_app.os, "replace", side_effect=OSError("Kein Platz")), \
             streaming_app.app.test_request_context("/"):
            with self.assertRaises(HTTPException) as caught:
                streaming_app.write_custom_asset("html", "NEU" * 100)

        self.assertEqual(caught.exception.code, 500)
        # Kein Teilinhalt: die Datei ist unveraendert.
        self.assertEqual(target.read_text(encoding="utf-8"), "ALT")

    def test_failed_write_over_api_keeps_the_previous_content(self):
        self.login_admin()
        target = self.assets_dir / "custom.css"
        target.write_text("body{color:red}", encoding="utf-8")

        with patch.object(streaming_app.os, "replace", side_effect=OSError("Kein Platz")):
            response = self.client.put(
                "/api/custom/css",
                data=b"body{color:blue}",
                content_type="text/plain; charset=utf-8",
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(target.read_text(encoding="utf-8"), "body{color:red}")

    def test_write_creates_the_asset_directory_when_missing(self):
        missing_dir = self.root_dir / "neu" / "custom"
        self.patch_app(CUSTOM_ASSETS_DIR=missing_dir)

        with streaming_app.app.test_request_context("/"):
            streaming_app.write_custom_asset("js", "console.log(1);")

        self.assertEqual(
            (missing_dir / "custom.js").read_text(encoding="utf-8"), "console.log(1);"
        )

    def test_save_custom_config_replaces_atomically(self):
        real_replace = os.replace
        calls = []

        def recording_replace(src, dst):
            calls.append((str(src), str(dst)))
            real_replace(src, dst)

        with patch.object(streaming_app.os, "replace", side_effect=recording_replace), \
             streaming_app.app.test_request_context("/"):
            streaming_app.save_custom_config({"enabled": True})

        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].endswith(".tmp"))
        self.assertEqual(calls[0][1], str(self.assets_dir / "config.json"))
        self.assertTrue(streaming_app.load_custom_config()["enabled"])

    def test_failed_config_write_keeps_the_previous_flag(self):
        self.set_enabled(True)

        with patch.object(streaming_app.os, "replace", side_effect=OSError("Kein Platz")), \
             streaming_app.app.test_request_context("/"):
            with self.assertRaises(HTTPException) as caught:
                streaming_app.save_custom_config({"enabled": False})

        self.assertEqual(caught.exception.code, 500)
        self.assertTrue(streaming_app.load_custom_config()["enabled"])


class CustomAdminApiTests(CustomPageTestBase):
    """Routen der Admin-API und die oeffentlichen Custom-Assets."""

    ADMIN_ROUTES = [
        ("GET", "/api/custom"),
        ("GET", "/api/custom/examples"),
        ("GET", "/api/custom/examples.zip"),
        ("GET", "/api/custom/examples/beispiel.html"),
        ("GET", "/admin/custom/preview"),
        ("PUT", "/api/custom/html"),
        ("DELETE", "/api/custom/html"),
        ("POST", "/api/custom/enabled"),
    ]

    def test_admin_routes_reject_anonymous_requests(self):
        self.patch_app(ADMIN_TOKEN="test-admin-token")
        self.write_asset("custom.html", "<body>{{STREAM_PLAYER}}</body>")
        anonymous = streaming_app.app.test_client()

        for method, url in self.ADMIN_ROUTES:
            with self.subTest(url=url):
                response = anonymous.open(url, method=method)
                self.assertEqual(response.status_code, 403)

    def test_status_reports_files_sizes_and_flag(self):
        self.login_admin()
        self.write_asset("custom.html", "<body>{{STREAM_PLAYER}}</body>")
        self.write_asset("custom.css", "body{}")
        self.set_enabled(True)

        payload = self.client.get("/api/custom").get_json()

        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["directory"], str(self.assets_dir))
        self.assertEqual(payload["max_bytes"], streaming_app.CUSTOM_MAX_UPLOAD_BYTES)
        self.assertTrue(payload["files"]["html"]["exists"])
        self.assertTrue(payload["files"]["css"]["exists"])
        self.assertFalse(payload["files"]["js"]["exists"])
        self.assertEqual(payload["files"]["css"]["size"], len("body{}"))
        self.assertGreater(payload["files"]["html"]["mtime"], 0)
        self.assertEqual(
            payload["required_placeholders"],
            ["{{%s}}" % name for name in streaming_app.CUSTOM_REQUIRED_PLACEHOLDERS],
        )

    def test_status_warns_when_enabled_without_html(self):
        self.login_admin()
        self.set_enabled(True)

        payload = self.client.get("/api/custom").get_json()

        self.assertTrue(payload["enabled"])
        self.assertFalse(payload["active"])
        self.assertTrue(payload["warnings"])

    def test_enabled_route_persists_the_flag(self):
        self.login_admin()
        self.write_asset(
            "custom.html",
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>",
        )

        response = self.client.post("/api/custom/enabled", json={"enabled": True})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["enabled"])
        self.assertEqual(
            json.loads((self.assets_dir / "config.json").read_text(encoding="utf-8")),
            {"enabled": True},
        )
        self.assertTrue(streaming_app.custom_page_active())

        response = self.client.post("/api/custom/enabled", json={"enabled": False})

        self.assertFalse(response.get_json()["enabled"])
        self.assertFalse(streaming_app.custom_page_active())

    def test_enabled_route_rejects_invalid_payloads(self):
        self.login_admin()

        for payload in [{}, {"aktiv": True}, {"enabled": None}, {"enabled": []}]:
            with self.subTest(payload=payload):
                response = self.client.post("/api/custom/enabled", json=payload)
                self.assertEqual(response.status_code, 400)

    def test_delete_removes_only_the_requested_file(self):
        self.login_admin()
        self.write_asset("custom.html", "<body></body>")
        self.write_asset("custom.css", "body{}")

        response = self.client.delete("/api/custom/css")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["removed"])
        self.assertFalse((self.assets_dir / "custom.css").exists())
        self.assertTrue((self.assets_dir / "custom.html").exists())

        # Zweiter Aufruf ist kein Fehler, meldet aber nichts Geloeschtes.
        response = self.client.delete("/api/custom/css")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["removed"])

    def test_preview_renders_even_when_disabled(self):
        self.login_admin()
        self.write_asset(
            "custom.html",
            "<body {{STREAM_BODY_ATTRS}}>VORSCHAU-MARKER{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>",
        )
        self.set_enabled(False)

        preview = self.client.get("/admin/custom/preview")

        self.assertEqual(preview.status_code, 200)
        preview_body = preview.get_data(as_text=True)
        self.assertIn("VORSCHAU-MARKER", preview_body)
        self.assertNotIn("data-admin", preview_body)
        # Die oeffentliche Startseite bleibt derweil die Standardseite.
        self.assertIn(self.INDEX_MARKER, self.client.get("/").get_data(as_text=True))

    def test_preview_reports_missing_file(self):
        self.login_admin()

        response = self.client.get("/admin/custom/preview")

        self.assertEqual(response.status_code, 404)

    def test_public_assets_are_served_with_the_right_content_type(self):
        self.write_asset("custom.css", ".marke{color:red}")
        self.write_asset("custom.js", "window.marke = 1;")

        css = self.client.get("/custom/style.css")
        script = self.client.get("/custom/script.js")

        self.assertEqual(css.status_code, 200)
        self.assertEqual(css.headers["Content-Type"], "text/css; charset=utf-8")
        self.assertEqual(css.get_data(as_text=True), ".marke{color:red}")
        self.assertEqual(script.status_code, 200)
        self.assertEqual(
            script.headers["Content-Type"], "application/javascript; charset=utf-8"
        )
        self.assertEqual(script.get_data(as_text=True), "window.marke = 1;")

    def test_public_assets_stay_available_without_files(self):
        # Ohne Datei darf es keine 404 geben, sonst meldet der Browser Fehler.
        css = self.client.get("/custom/style.css")
        script = self.client.get("/custom/script.js")

        self.assertEqual(css.status_code, 200)
        self.assertEqual(css.get_data(as_text=True), "")
        self.assertEqual(script.status_code, 200)
        self.assertEqual(script.get_data(as_text=True), "")

    def test_examples_are_listed_and_downloadable(self):
        self.login_admin()
        (self.examples_dir / "beispiel.html").write_text("<html>{{STREAM_PLAYER}}</html>", encoding="utf-8")
        (self.examples_dir / "beispiel.css").write_text("body{}", encoding="utf-8")
        # Nicht erlaubte Endung und Unterverzeichnis werden ignoriert.
        (self.examples_dir / "boese.exe").write_bytes(b"MZ")
        (self.examples_dir / "unterordner").mkdir()

        payload = self.client.get("/api/custom/examples").get_json()
        names = [entry["name"] for entry in payload["examples"]]

        self.assertEqual(names, ["beispiel.css", "beispiel.html"])
        for entry in payload["examples"]:
            self.assertGreater(entry["size"], 0)

        download = self.client.get("/api/custom/examples/beispiel.html")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.get_data(as_text=True), "<html>{{STREAM_PLAYER}}</html>")

    def test_examples_zip_contains_every_example(self):
        self.login_admin()
        (self.examples_dir / "beispiel.html").write_text("<html></html>", encoding="utf-8")
        (self.examples_dir / "beispiel.css").write_text("body{}", encoding="utf-8")

        response = self.client.get("/api/custom/examples.zip")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(response.get_data())) as archive:
            self.assertEqual(sorted(archive.namelist()), ["beispiel.css", "beispiel.html"])
            self.assertEqual(archive.read("beispiel.css").decode("utf-8"), "body{}")

    def test_example_listing_survives_a_missing_directory(self):
        self.login_admin()
        self.patch_app(CUSTOM_EXAMPLES_DIR=self.root_dir / "gibt-es-nicht")

        response = self.client.get("/api/custom/examples")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["examples"], [])

    def test_saved_content_can_be_read_back(self):
        self.login_admin()
        html = "<body {{STREAM_BODY_ATTRS}}>Ümläute{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"

        self.client.put(
            "/api/custom/html",
            data=html.encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )
        response = self.client.get("/api/custom/html")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), html)
        # Der Editor-Inhalt darf nie als HTML dieser Origin ausgeliefert werden.
        self.assertEqual(response.headers["Content-Type"], "text/plain; charset=utf-8")


class CustomPlaceholderSinglePassTests(CustomPageTestBase):
    """Platzhalter werden in genau EINEM Durchlauf ersetzt.

    Ein Teil der Platzhalterwerte enthaelt Daten aus der Anfrage -- z.B. die aus
    X-Forwarded-Host abgeleitete og:url in {{STREAM_HEAD}}. escape_html()
    neutralisiert { und } nicht. Wuerde nacheinander ersetzt, koennte ein
    unauthentifizierter Angreifer ueber diesen Header weitere serverseitige
    Bloecke in die Seite einschleusen."""

    # Der Header schmuggelt einen Platzhalter in die og:url der Antwort.
    FORWARDED_HOST = "evil.test{{STREAM_SCRIPTS}}"
    # Bindet {{STREAM_HEAD}} ein, aber bewusst NICHT {{STREAM_SCRIPTS}}: jedes
    # Skript in der Antwort stammt dann zwingend aus dem Header.
    PAGE_WITHOUT_SCRIPTS = (
        "<head>{{STREAM_HEAD}}</head>"
        "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}</body>"
    )
    PAGE_WITH_SCRIPTS = (
        "<head>{{STREAM_HEAD}}</head>"
        "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
    )

    def get_with_forwarded_host(self):
        return self.client.get("/", headers={"X-Forwarded-Host": self.FORWARDED_HOST})

    def test_forwarded_host_cannot_inject_a_script_tag(self):
        self.activate_custom_page(self.PAGE_WITHOUT_SCRIPTS)

        response = self.get_with_forwarded_host()
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        # Die Seite fordert keine Skripte an -- also darf auch keines drinstehen.
        self.assertNotIn("<script", body)
        self.assertNotIn("hls.min.js", body)
        self.assertNotIn("js/app.js", body)
        # Der Header-Wert bleibt woertlich in der og:url stehen.
        self.assertIn('content="http://evil.test{{STREAM_SCRIPTS}}"', body)

    def test_forwarded_host_does_not_duplicate_the_script_block(self):
        self.activate_custom_page(self.PAGE_WITH_SCRIPTS)

        response = self.get_with_forwarded_host()
        body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        # Genau ein Satz Skripte: der aus der Seite selbst, keiner aus dem Header.
        self.assertEqual(body.count("hls.min.js"), 1)
        self.assertEqual(body.count("js/app.js"), 1)
        self.assertEqual(body.count("/custom/script.js"), 1)
        self.assertIn("evil.test{{STREAM_SCRIPTS}}", body)

    def test_placeholder_value_that_looks_like_a_placeholder_stays_literal(self):
        # Textwerte werden nur escaped eingesetzt, und escape_html() laesst
        # geschweifte Klammern unveraendert. Geprueft werden beide Richtungen:
        # {{SITE_TITLE}} zeigt auf einen frueher, {{PAGE_TITLE}} auf einen
        # spaeter einsortierten Platzhalter -- in welcher Reihenfolge auch immer
        # ersetzt wuerde, ein zweiter Durchlauf faellt auf.
        self.patch_app(
            SITE_TITLE="{{STREAM_SCRIPTS}}",
            PAGE_TITLE="{{FOOTER_TEXT}}",
            FOOTER_TEXT="FUSSZEILEN-MARKER",
        )
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}><h1>{{SITE_TITLE}}</h1>"
            "<h2>{{PAGE_TITLE}}</h2>{{STREAM_PLAYER}}</body>"
        )

        body = self.client.get("/").get_data(as_text=True)

        self.assertIn("<h1>{{STREAM_SCRIPTS}}</h1>", body)
        self.assertIn("<h2>{{FOOTER_TEXT}}</h2>", body)
        self.assertNotIn("hls.min.js", body)
        self.assertNotIn("FUSSZEILEN-MARKER", body)

    def test_every_placeholder_is_expanded_exactly_once(self):
        # Jeder Platzhalterwert enthaelt selbst einen gueltigen Platzhalter. Ein
        # zweiter Durchlauf wuerde ihn ebenfalls ersetzen und die Marker
        # ineinander verschachteln.
        values = {
            name: "[%s:{{STREAM_SCRIPTS}}]" % name
            for name in streaming_app.CUSTOM_PLACEHOLDER_NAMES
        }
        self.activate_custom_page(
            "".join("{{%s}}" % name for name in streaming_app.CUSTOM_PLACEHOLDER_NAMES)
        )

        with patch.object(
            streaming_app, "build_custom_placeholders", return_value=values
        ):
            body = self.client.get("/").get_data(as_text=True)

        for name in streaming_app.CUSTOM_PLACEHOLDER_NAMES:
            with self.subTest(name=name):
                self.assertEqual(body.count("[%s:{{STREAM_SCRIPTS}}]" % name), 1)
        self.assertEqual(
            body.count("{{STREAM_SCRIPTS}}"),
            len(streaming_app.CUSTOM_PLACEHOLDER_NAMES),
        )

    def test_render_custom_page_keeps_placeholder_like_values_literal(self):
        # Direkter Test der Substitution: der Wert von {{SITE_TITLE}} sieht aus
        # wie ein Platzhalter, darf aber nicht noch einmal ersetzt werden.
        self.write_asset("custom.html", "<body>{{SITE_TITLE}}|{{PAGE_TITLE}}</body>")
        values = dict.fromkeys(streaming_app.CUSTOM_PLACEHOLDER_NAMES, "")
        values["SITE_TITLE"] = "{{PAGE_TITLE}}"
        values["PAGE_TITLE"] = "EXPANDIERT"

        with streaming_app.app.test_request_context("/"), \
             patch.object(streaming_app, "build_custom_placeholders", return_value=values):
            body = streaming_app.render_custom_page(False).get_data(as_text=True)

        self.assertEqual(body, "<body>{{PAGE_TITLE}}|EXPANDIERT</body>")

    def test_placeholder_values_with_backslashes_stay_literal(self):
        # Backslash-Sequenzen wie \1 oder \g<0> sind Gruppenreferenzen einer
        # Ersetzung -- sie muessen woertlich in der Seite landen.
        self.write_asset("custom.html", "<body>{{SITE_TITLE}}</body>")
        values = dict.fromkeys(streaming_app.CUSTOM_PLACEHOLDER_NAMES, "")
        values["SITE_TITLE"] = r"C:\pfad\1\g<0>"

        with streaming_app.app.test_request_context("/"), \
             patch.object(streaming_app, "build_custom_placeholders", return_value=values):
            body = streaming_app.render_custom_page(False).get_data(as_text=True)

        self.assertEqual(body, r"<body>C:\pfad\1\g<0></body>")


class CustomEmptyHtmlTests(CustomPageTestBase):
    """Eine leere custom.html liefert nie eine weisse Seite aus."""

    # Reine Whitespace-Varianten gelten als "kein Inhalt".
    EMPTY_VARIANTS = ["", " ", "\n", "\r\n", "\t\n   \n\t"]

    def test_empty_html_serves_the_default_page(self):
        for text in self.EMPTY_VARIANTS:
            with self.subTest(text=repr(text)):
                self.activate_custom_page(text)

                response = self.client.get("/")
                body = response.get_data(as_text=True)

                self.assertEqual(response.status_code, 200)
                # Standardseite statt leerem Body mit HTTP 200.
                self.assertIn(self.INDEX_MARKER, body)
                self.assertFalse(streaming_app.custom_page_active())

    def test_status_reports_empty_html_as_inactive(self):
        self.login_admin()
        self.activate_custom_page("   \n  ")

        payload = self.client.get("/api/custom").get_json()

        self.assertTrue(payload["enabled"])
        self.assertFalse(payload["active"])
        # Die Datei liegt da, sie ist nur wirkungslos.
        self.assertTrue(payload["files"]["html"]["exists"])
        self.assertTrue(any("leer" in warning for warning in payload["warnings"]))

    def test_empty_html_warns_only_about_being_empty(self):
        # Ohne Inhalt sind auch alle Pflicht-Platzhalter formal "fehlend" --
        # diese Zusatzmeldungen wuerden nur vom eigentlichen Problem ablenken.
        self.login_admin()
        self.activate_custom_page("\n")

        warnings = self.client.get("/api/custom").get_json()["warnings"]
        joined = " ".join(warnings)

        self.assertIn("leer", joined)
        for name in streaming_app.CUSTOM_REQUIRED_PLACEHOLDERS:
            with self.subTest(name=name):
                self.assertNotIn("{{%s}}" % name, joined)

    def test_render_custom_page_refuses_empty_html(self):
        self.write_asset("custom.html", "\n\n")

        with streaming_app.app.test_request_context("/"):
            with self.assertRaises(ValueError):
                streaming_app.render_custom_page(False)

    def test_preview_reports_empty_html(self):
        self.login_admin()
        self.write_asset("custom.html", "   \n")

        response = self.client.get("/admin/custom/preview")

        self.assertEqual(response.status_code, 400)


class CustomEmptyUploadTests(CustomPageTestBase):
    """PUT mit leerem Body kuerzt keine vorhandene Datei auf 0 Bytes."""

    EMPTY_BODIES = ["", " ", "\n", "\r\n\t "]

    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_empty_upload_is_rejected_and_keeps_the_file(self):
        for text in self.EMPTY_BODIES:
            with self.subTest(text=repr(text)):
                self.write_asset("custom.html", "ORIGINAL")

                response = self.client.put(
                    "/api/custom/html",
                    data=text.encode("utf-8"),
                    content_type="text/plain; charset=utf-8",
                )

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    (self.assets_dir / "custom.html").read_text(encoding="utf-8"),
                    "ORIGINAL",
                )

    def test_empty_json_upload_is_rejected_and_keeps_the_file(self):
        for text in self.EMPTY_BODIES:
            with self.subTest(text=repr(text)):
                self.write_asset("custom.css", "body{color:red}")

                response = self.client.put("/api/custom/css", json={"content": text})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    (self.assets_dir / "custom.css").read_text(encoding="utf-8"),
                    "body{color:red}",
                )

    def test_empty_upload_creates_no_file_at_all(self):
        response = self.client.put(
            "/api/custom/js", data=b"   ", content_type="text/plain; charset=utf-8"
        )

        self.assertEqual(response.status_code, 400)
        # Auch keine liegengebliebene .tmp-Datei.
        self.assertEqual(self.stored_files(), [])

    def test_deleting_is_the_way_to_remove_a_file(self):
        self.write_asset("custom.html", "ORIGINAL")

        self.assertEqual(
            self.client.put(
                "/api/custom/html", data=b"", content_type="text/plain; charset=utf-8"
            ).status_code,
            400,
        )
        self.assertTrue((self.assets_dir / "custom.html").is_file())

        self.assertEqual(self.client.delete("/api/custom/html").status_code, 200)
        self.assertFalse((self.assets_dir / "custom.html").exists())


class CustomDuplicatePlaceholderTests(CustomPageTestBase):
    """Ein mehrfach verwendeter Pflicht-Platzhalter wird gemeldet: er wird an
    jeder Fundstelle eingesetzt und erzeugt so doppelte Element-IDs bzw.
    doppelt geladene Skripte."""

    def test_duplicate_required_placeholder_is_detected(self):
        html = (
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_PLAYER}}"
            "{{STREAM_SCRIPTS}}</body>"
        )

        self.assertEqual(
            streaming_app.duplicate_required_placeholders(html),
            [("{{STREAM_PLAYER}}", 2)],
        )

    def test_single_use_reports_no_duplicate(self):
        html = "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"

        self.assertEqual(streaming_app.duplicate_required_placeholders(html), [])

    def test_status_warning_names_the_duplicated_placeholder(self):
        self.login_admin()
        self.write_asset(
            "custom.html",
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}"
            "{{STREAM_SCRIPTS}}{{STREAM_SCRIPTS}}{{STREAM_SCRIPTS}}</body>",
        )

        warnings = self.client.get("/api/custom").get_json()["warnings"]
        matching = [
            warning for warning in warnings if "{{STREAM_SCRIPTS}}" in warning
        ]

        # Genau eine Meldung, und sie nennt Platzhalter und Fundzahl.
        self.assertEqual(len(matching), 1)
        self.assertIn("3", matching[0])

    def test_upload_with_a_duplicate_is_saved_with_a_warning(self):
        self.login_admin()
        html = (
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_PLAYER}}"
            "{{STREAM_SCRIPTS}}</body>"
        )

        response = self.client.put(
            "/api/custom/html",
            data=html.encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

        # Kein harter Fehler: die Datei wird gespeichert, der Admin gewarnt.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (self.assets_dir / "custom.html").read_text(encoding="utf-8"), html
        )
        self.assertTrue(
            any(
                "{{STREAM_PLAYER}}" in warning
                for warning in response.get_json()["warnings"]
            )
        )

    def test_duplicate_placeholder_is_expanded_at_every_occurrence(self):
        # Die Warnung beschreibt genau dieses Verhalten -- jede Fundstelle wird
        # einmal ersetzt, keine mehrfach.
        self.activate_custom_page(
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}"
            "{{STREAM_SCRIPTS}}{{STREAM_SCRIPTS}}</body>"
        )

        body = self.client.get("/").get_data(as_text=True)

        self.assertEqual(body.count("hls.min.js"), 2)
        self.assertNotIn("{{STREAM_SCRIPTS}}", body)


class CustomHtmlAttrsPlaceholderTests(CustomPageTestBase):
    """{{HTML_ATTRS}} reproduziert die Attribute, die index.html ans <html>-Tag
    schreibt. data-theme waehlt das Programm, data-palette die Farbpalette aus
    theme.css (:root[data-palette="..."]). Ohne den Platzhalter ginge eine
    konfigurierte Palette auf der Custom-Seite still verloren."""

    CUSTOM_PAGE = "\n".join(
        [
            "<!doctype html>",
            '<html lang="de" {{HTML_ATTRS}}>',
            "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>",
            "</html>",
        ]
    )

    def html_attrs(self):
        """Der Wert des Platzhalters fuer die aktuelle Konfiguration."""
        with streaming_app.app.test_request_context("/"):
            return streaming_app.build_custom_placeholders(
                streaming_app.render_page_context(False)
            )["HTML_ATTRS"]

    def html_tag(self, body):
        """Schneidet den <html ...>-Tag aus einer Antwort heraus."""
        start = body.find("<html")
        self.assertNotEqual(start, -1, "<html>-Tag fehlt in der Antwort")
        end = body.find(">", start)
        self.assertNotEqual(end, -1, "<html>-Tag ist nicht geschlossen")
        return body[start:end + 1]

    def attribute_value(self, tag, name):
        """Liest einen Attributwert aus dem <html ...>-Tag, None wenn er fehlt."""
        marker = '%s="' % name
        start = tag.find(marker)
        if start == -1:
            return None
        start += len(marker)
        return tag[start:tag.find('"', start)]

    def custom_html_tag(self):
        self.activate_custom_page(self.CUSTOM_PAGE)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        return self.html_tag(response.get_data(as_text=True))

    def test_html_attrs_is_a_known_placeholder(self):
        self.assertIn("HTML_ATTRS", streaming_app.CUSTOM_PLACEHOLDER_NAMES)

    def test_html_attrs_is_optional(self):
        # Der Platzhalter ist bewusst keine Pflicht: eine Seite ohne ihn darf
        # nicht bemaengelt werden.
        self.assertNotIn("HTML_ATTRS", streaming_app.CUSTOM_REQUIRED_PLACEHOLDERS)
        self.assertNotIn(
            "{{HTML_ATTRS}}",
            streaming_app.missing_required_placeholders(
                "<body {{STREAM_BODY_ATTRS}}>{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
            ),
        )

    def test_theme_and_palette_are_both_set(self):
        self.patch_app(SCHEDULE_NAME="programm-marker", SITE_THEME="palette-marker")

        tag = self.custom_html_tag()

        self.assertEqual(self.attribute_value(tag, "data-theme"), "programm-marker")
        self.assertEqual(self.attribute_value(tag, "data-palette"), "palette-marker")

    def test_default_theme_sets_no_palette(self):
        # "default" ist der Normalfall und steht in theme.css unter :root.
        self.patch_app(SCHEDULE_NAME="programm-marker", SITE_THEME="default")

        tag = self.custom_html_tag()

        self.assertEqual(self.attribute_value(tag, "data-theme"), "programm-marker")
        self.assertNotIn("data-palette", tag)

    def test_palette_without_schedule_name(self):
        self.patch_app(SCHEDULE_NAME="", SITE_THEME="palette-marker")

        tag = self.custom_html_tag()

        self.assertNotIn("data-theme", tag)
        self.assertEqual(self.attribute_value(tag, "data-palette"), "palette-marker")

    def test_html_attrs_is_empty_when_there_is_nothing_to_set(self):
        self.patch_app(SCHEDULE_NAME="", SITE_THEME="default")

        self.assertEqual(self.html_attrs(), "")

        tag = self.custom_html_tag()

        self.assertNotIn("data-theme", tag)
        self.assertNotIn("data-palette", tag)

    def test_html_attrs_matches_the_default_page(self):
        # Custom- und Standardseite muessen dieselbe Palette setzen, sonst
        # sieht die Custom-Seite still anders aus als konfiguriert.
        for schedule_name, site_theme in [
            ("programm-marker", "palette-marker"),
            ("programm-marker", "default"),
            ("", "palette-marker"),
            ("", "default"),
        ]:
            with self.subTest(schedule_name=schedule_name, site_theme=site_theme):
                self.patch_app(SCHEDULE_NAME=schedule_name, SITE_THEME=site_theme)
                self.set_enabled(False)
                index_tag = self.html_tag(self.client.get("/").get_data(as_text=True))

                custom_tag = self.custom_html_tag()

                for name in ["data-theme", "data-palette"]:
                    self.assertEqual(
                        self.attribute_value(index_tag, name),
                        self.attribute_value(custom_tag, name),
                    )

    def test_html_attrs_escapes_quotes(self):
        # Sonst koennte ein Konfigurationswert aus dem Attribut ausbrechen.
        self.patch_app(SCHEDULE_NAME='pro"gramm', SITE_THEME='pa"lette')

        attrs = self.html_attrs()

        self.assertNotIn('pro"gramm', attrs)
        self.assertNotIn('pa"lette', attrs)
        # Nur noch die vier Anfuehrungszeichen der beiden Attribute.
        self.assertEqual(attrs.count('"'), 4)


class CustomActiveFlagTests(CustomPageTestBase):
    """'active' ist genau dann true, wenn der Schalter an ist UND eine
    nicht-leere custom.html vorliegt. Der Wert muss exakt dem entsprechen, was
    '/' tatsaechlich ausliefert."""

    CUSTOM_MARKER = "AKTIV-MARKER"
    VALID_HTML = (
        "<body {{STREAM_BODY_ATTRS}}>AKTIV-MARKER{{STREAM_PLAYER}}"
        "{{STREAM_SCRIPTS}}</body>"
    )
    # (enabled, Inhalt der custom.html oder None fuer "Datei fehlt", erwartet)
    CASES = [
        (True, VALID_HTML, True),
        (False, VALID_HTML, False),
        (True, None, False),
        (False, None, False),
        (True, "", False),
        (True, "   \n", False),
        (False, "", False),
    ]

    def setUp(self):
        super().setUp()
        self.login_admin()

    def apply_case(self, enabled, html):
        target = self.assets_dir / "custom.html"
        if html is None:
            if target.exists():
                target.unlink()
        else:
            self.write_asset("custom.html", html)
        self.set_enabled(enabled)

    def test_active_flag_matches_the_configuration(self):
        for enabled, html, expected in self.CASES:
            with self.subTest(enabled=enabled, html=repr(html)):
                self.apply_case(enabled, html)

                payload = self.client.get("/api/custom").get_json()

                self.assertEqual(payload["enabled"], enabled)
                self.assertEqual(payload["active"], expected)
                self.assertEqual(streaming_app.custom_page_active(), expected)

    def test_active_flag_matches_the_served_page(self):
        for enabled, html, expected in self.CASES:
            with self.subTest(enabled=enabled, html=repr(html)):
                self.apply_case(enabled, html)

                body = self.client.get("/").get_data(as_text=True)

                if expected:
                    self.assertIn(self.CUSTOM_MARKER, body)
                    self.assertNotIn(self.INDEX_MARKER, body)
                else:
                    self.assertIn(self.INDEX_MARKER, body)
                    self.assertNotIn(self.CUSTOM_MARKER, body)

    def test_unreadable_html_is_not_active(self):
        self.set_enabled(True)
        (self.assets_dir / "custom.html").write_bytes(b"\xff\xfe " + self.CUSTOM_MARKER.encode())

        payload = self.client.get("/api/custom").get_json()

        self.assertTrue(payload["enabled"])
        self.assertFalse(payload["active"])
        # Die Datei existiert, ist aber nicht auslieferbar.
        self.assertTrue(payload["files"]["html"]["exists"])
        self.assertFalse(streaming_app.custom_page_active())

    def test_enabled_route_reports_active_only_with_content(self):
        response = self.client.post("/api/custom/enabled", json={"enabled": True})

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["enabled"])
        # Schalter an, aber noch keine Datei -> noch nicht aktiv.
        self.assertFalse(payload["active"])

        upload = self.client.put(
            "/api/custom/html",
            data=self.VALID_HTML.encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

        self.assertEqual(upload.status_code, 200)
        self.assertTrue(upload.get_json()["active"])
        self.assertIn(self.CUSTOM_MARKER, self.client.get("/").get_data(as_text=True))

    def test_delete_switches_back_to_the_default_page(self):
        self.apply_case(True, self.VALID_HTML)

        response = self.client.delete("/api/custom/html")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        # Der Schalter bleibt an, aktiv ist die Seite trotzdem nicht mehr.
        self.assertTrue(payload["enabled"])
        self.assertFalse(payload["active"])
        self.assertIn(self.INDEX_MARKER, self.client.get("/").get_data(as_text=True))


# ---------------------------------------------------------------------------
# Zugangsschutz per geheimem Link
# ---------------------------------------------------------------------------


class AccessControlTestBase(CustomPageTestBase):
    """Gemeinsame Basis fuer die Tests des Zugangsschutzes.

    Erbt Temp-Verzeichnis, Test-Client, patch_app() und login_admin() von
    CustomPageTestBase und haengt eine eigene, leere Zustandsdatenbank daran --
    die echte STATE_DB darf ein Test nie anfassen. Die Datenbankdatei wird
    bewusst NICHT vorab angelegt: im Auslieferungszustand darf '/' ueberhaupt
    keine Datenbank erzeugen."""

    # Marker der Sperrseite (templates/locked.html). INDEX_MARKER taugt hier
    # NICHT zur Unterscheidung -- der Sprunglink steht auch auf der Sperrseite.
    LOCKED_MARKER = "Diese Übertragung ist privat"
    # Marker der Standardseite (templates/index.html): das Player-Element.
    PLAYER_MARKER = 'id="video"'
    CUSTOM_MARKER = "CUSTOM-SEITE-MARKER"

    def setUp(self):
        super().setUp()
        self.db_path = self.root_dir / "state.db"
        self.patch_app(
            STATE_DB=str(self.db_path),
            # init_db() merkt sich prozessweit, dass die Tabellen stehen. Fuer
            # die frische Test-Datenbank muss dieses Flag zurueckgesetzt sein.
            db_ready=False,
            ACCESS_TOKENS=(),
            access_setting_last_known=False,
            # Auch der Kurzzeit-Cache der Einstellung startet leer -- sonst
            # haenge das Ergebnis eines Tests am Ablauf des vorherigen.
            access_setting_cache=(0.0, False),
            access_setting_cache_db="",
        )

    # -- Hilfen -------------------------------------------------------------

    def custom_page_html(self):
        """Minimale Custom-Startseite mit allen Pflicht-Platzhaltern."""
        return (
            "<body {{STREAM_BODY_ATTRS}}>%s{{STREAM_PLAYER}}{{STREAM_SCRIPTS}}</body>"
            % self.CUSTOM_MARKER
        )

    def enable_access_control(self):
        """Schaltet den Schutz ueber die Einstellung in der Datenbank ein."""
        streaming_app.write_app_setting(streaming_app.ACCESS_SETTING_KEY, "1")

    def insert_token(
        self,
        token,
        token_id=None,
        label="",
        expires_at=0.0,
        revoked=0,
    ):
        """Legt einen Token direkt in der Datenbank an und liefert seine Id."""
        streaming_app.init_db()
        token_id = token_id or ("id-%s" % token)
        with streaming_app.connect_db() as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO access_tokens(
                        id, token, label, created_at, expires_at,
                        last_used_at, use_count, revoked
                    ) VALUES(?, ?, ?, ?, ?, 0, 0, ?)
                    """,
                    (token_id, token, label, time.time(), float(expires_at), int(revoked)),
                )
        return token_id

    def read_token_row(self, token_id):
        with streaming_app.connect_db() as conn:
            return conn.execute(
                "SELECT * FROM access_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()

    def cookie_header(self, response, name):
        """Der Set-Cookie-Header zu <name> oder '' -- Werkzeug liefert pro
        Cookie einen eigenen Header."""
        for header in response.headers.getlist("Set-Cookie"):
            if header.startswith("%s=" % name):
                return header
        return ""

    def assert_default_page(self, response):
        """Die Standardseite mit Player, HLS-URL und Zuschauer-Cookie."""
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(self.PLAYER_MARKER, body)
        self.assertIn("/hls/%s.m3u8" % streaming_app.STREAM_NAME, body)
        self.assertNotIn(self.LOCKED_MARKER, body)
        self.assertTrue(self.cookie_header(response, streaming_app.HLS_VIEWER_COOKIE))

    def assert_locked_page(self, response, message=""):
        """Die Sperrseite: HTTP 403, kein Zuschauer-Cookie, keine Stream-Daten.
        Ohne stream_viewer gibt nginx die HLS-Segmente nicht heraus -- das ist
        der eigentliche Schutz."""
        self.assertEqual(response.status_code, 403)
        body = response.get_data(as_text=True)
        self.assertIn(self.LOCKED_MARKER, body)
        self.assertNotIn("/hls/", body)
        self.assertNotIn("app.js", body)
        self.assertNotIn(self.CUSTOM_MARKER, body)
        self.assertEqual(self.cookie_header(response, streaming_app.HLS_VIEWER_COOKIE), "")
        if message:
            self.assertIn(message, body)


class AccessControlBackwardCompatibilityTests(AccessControlTestBase):
    """Oberste Anforderung: ohne jede Konfiguration aendert sich nichts.

    Kein ACCESS_TOKENS, kein Eintrag in app_settings -- die drei Instanzen
    (Speyer, Schwegenheim, Hochzeit) laufen nach dem Pull mit unveraenderter
    .env exakt weiter wie bisher."""

    def test_access_control_is_off_out_of_the_box(self):
        self.assertFalse(streaming_app.access_control_enabled())

    def test_index_serves_the_default_page_unchanged(self):
        response = self.client.get("/")

        self.assert_default_page(response)
        self.assertIn(self.INDEX_MARKER, response.get_data(as_text=True))

    def test_index_still_sets_the_viewer_cookie(self):
        header = self.cookie_header(self.client.get("/"), streaming_app.HLS_VIEWER_COOKIE)

        self.assertTrue(header)
        self.assertNotIn(
            "%s=" % streaming_app.ACCESS_COOKIE_NAME,
            "".join(self.client.get("/").headers.getlist("Set-Cookie")),
        )

    def test_custom_start_page_is_served_unchanged(self):
        self.activate_custom_page(self.custom_page_html())

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(self.CUSTOM_MARKER, body)
        self.assertIn("/hls/%s.m3u8" % streaming_app.STREAM_NAME, body)
        self.assertTrue(self.cookie_header(response, streaming_app.HLS_VIEWER_COOKIE))

    def test_start_page_creates_no_database(self):
        # Ohne Konfiguration darf '/' die Datenbank nicht einmal anlegen --
        # sonst wuerde ein Pull auf einer Instanz ohne Schreibrecht scheitern.
        self.client.get("/")

        self.assertFalse(self.db_path.exists())

    def test_access_parameter_is_ignored_while_protection_is_off(self):
        response = self.client.get("/?access=irgendein-code")

        self.assert_default_page(response)

    def test_access_page_redirects_to_index_while_protection_is_off(self):
        response = self.client.get("/access")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_invitation_link_redirects_while_protection_is_off(self):
        # Ein alter Einladungslink aus einem Chat darf auf einer wieder
        # oeffentlichen Seite keine Sperrseite zeigen, sondern muss wie
        # GET /access einfach auf die Startseite fuehren.
        response = self.client.get("/access/irgendein-code")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        # Ohne Schutz gibt es auch nichts freizuschalten: kein Zugangs-Cookie.
        self.assertEqual(self.cookie_header(response, streaming_app.ACCESS_COOKIE_NAME), "")
        # Und die Datenbank wird dafuer nicht angelegt.
        self.assertFalse(self.db_path.exists())

    def test_form_submission_redirects_while_protection_is_off(self):
        response = self.client.post("/access", data={"token": "irgendein-code"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        self.assertEqual(self.cookie_header(response, streaming_app.ACCESS_COOKIE_NAME), "")
        self.assertFalse(self.db_path.exists())

    def test_empty_setting_row_keeps_the_protection_off(self):
        streaming_app.write_app_setting(streaming_app.ACCESS_SETTING_KEY, "0")

        self.assertFalse(streaming_app.access_control_enabled())
        self.assert_default_page(self.client.get("/"))


class AccessDatabaseSchemaTests(AccessControlTestBase):
    """init_db() legt die neuen Tabellen auch auf einer bestehenden alten
    Datenbank an -- ohne DROP, ohne ALTER an bestehenden Spalten."""

    def build_legacy_database(self):
        """Eine Datenbank im Stand VOR diesem Feature: viewer_stats und
        satellites samt Daten, aber ohne access_tokens und app_settings."""
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE viewer_stats (ts INTEGER PRIMARY KEY, count INTEGER NOT NULL)")
        conn.execute(
            """
            CREATE TABLE satellites (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL,
                cpu_percent REAL NOT NULL DEFAULT 0,
                bandwidth_mbps REAL NOT NULL DEFAULT 0,
                viewer_count INTEGER NOT NULL DEFAULT 0,
                capacity_max_viewers INTEGER NOT NULL DEFAULT 100,
                last_heartbeat REAL NOT NULL,
                registered_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT INTO viewer_stats(ts, count) VALUES(?, ?)", (1000, 7))
        conn.execute(
            "INSERT INTO satellites(id, name, url, last_heartbeat, registered_at) "
            "VALUES(?, ?, ?, ?, ?)",
            ("sat-1", "node1", "https://node1.example.com/hls", 123.0, 100.0),
        )
        conn.commit()
        return conn

    def table_names(self):
        with streaming_app.connect_db() as conn:
            return {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }

    def column_names(self, table):
        with streaming_app.connect_db() as conn:
            return [
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(%s)" % table).fetchall()
            ]

    def test_init_db_upgrades_an_existing_database(self):
        legacy = self.build_legacy_database()

        streaming_app.init_db()

        tables = self.table_names()
        self.assertIn("access_tokens", tables)
        self.assertIn("app_settings", tables)
        # Bestandsdaten bleiben unangetastet.
        self.assertEqual(
            legacy.execute("SELECT count FROM viewer_stats WHERE ts = 1000").fetchone()[0],
            7,
        )
        self.assertEqual(
            legacy.execute("SELECT name FROM satellites WHERE id = 'sat-1'").fetchone()[0],
            "node1",
        )
        # Die bestehende Nachruest-Spalte wird weiterhin ergaenzt.
        self.assertIn("observed_ip", self.column_names("satellites"))

    def test_init_db_is_idempotent(self):
        self.build_legacy_database()

        streaming_app.init_db()
        self.insert_token("geheim-1")
        # Das Flag zuruecksetzen erzwingt einen echten zweiten Durchlauf --
        # sonst waere der zweite Aufruf nur ein no-op.
        streaming_app.db_ready = False
        streaming_app.init_db()

        self.assertIn("access_tokens", self.table_names())
        with streaming_app.connect_db() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0],
                1,
            )

    def test_new_tables_have_the_specified_columns(self):
        streaming_app.init_db()

        self.assertEqual(
            self.column_names("access_tokens"),
            [
                "id",
                "token",
                "label",
                "created_at",
                "expires_at",
                "last_used_at",
                "use_count",
                "revoked",
            ],
        )
        self.assertEqual(self.column_names("app_settings"), ["key", "value"])

    def test_token_defaults_mean_unlimited_and_unused(self):
        streaming_app.init_db()
        with streaming_app.connect_db() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO access_tokens(id, token, created_at) VALUES(?, ?, ?)",
                    ("id-1", "geheim-1", 1000.0),
                )

        row = self.read_token_row("id-1")

        self.assertEqual(row["label"], "")
        self.assertEqual(row["expires_at"], 0)
        self.assertEqual(row["last_used_at"], 0)
        self.assertEqual(row["use_count"], 0)
        self.assertEqual(row["revoked"], 0)

    def test_settings_are_stored_as_an_upsert(self):
        streaming_app.write_app_setting("access_control_enabled", "1")
        streaming_app.write_app_setting("access_control_enabled", "0")

        self.assertEqual(streaming_app.read_app_setting("access_control_enabled"), "0")
        self.assertEqual(streaming_app.read_app_setting("gibt-es-nicht", "vorgabe"), "vorgabe")


class AccessSettingFallbackTests(AccessControlTestBase):
    """Eine Stoerung der Datenbank darf den Schutz nicht lautlos abschalten.

    Fehlt die state.db im Betrieb (Wartung, falsch gemountetes Volume, ein
    Healthcheck legt sie leer neu an) oder laesst sie sich nicht lesen, gilt der
    zuletzt erfolgreich gelesene Stand. Sonst lieferte '/' wieder 200 samt
    Zuschauer-Cookie -- und damit gaebe nginx auch /hls/ heraus."""

    def setUp(self):
        super().setUp()
        # Lange Cache-Zeit: diese Tests pruefen die Rueckfallebene, nicht das
        # Ablaufen des Kurzzeit-Caches.
        self.patch_app(STATE_CACHE_SECONDS=3600)

    def test_missing_database_keeps_a_protected_instance_locked(self):
        self.enable_access_control()
        # Erst einmal regulaer lesen -- danach kennt der Prozess den Stand.
        self.assert_locked_page(self.client.get("/"))

        self.db_path.unlink()
        streaming_app.invalidate_access_setting_cache()

        self.assertTrue(streaming_app.access_control_enabled())
        self.assert_locked_page(streaming_app.app.test_client().get("/"))
        # Die fehlende Datei darf dabei nicht neu angelegt werden.
        self.assertFalse(self.db_path.exists())

    def test_missing_database_also_locks_out_an_unlocked_visitor(self):
        self.enable_access_control()
        self.insert_token("geheimer-code")
        self.client.get("/access/geheimer-code")
        self.assert_default_page(self.client.get("/"))

        self.db_path.unlink()
        streaming_app.invalidate_access_setting_cache()

        # Ohne Datenbank laesst sich das Cookie nicht mehr gegen den Token
        # pruefen -- im Zweifel bleibt die Seite zu.
        self.assert_locked_page(self.client.get("/"))

    def test_unreadable_setting_keeps_a_protected_instance_locked(self):
        self.enable_access_control()
        self.assert_locked_page(self.client.get("/"))
        streaming_app.invalidate_access_setting_cache()

        with patch.object(
            streaming_app,
            "read_app_setting",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            self.assertTrue(streaming_app.access_control_enabled())
            self.assert_locked_page(streaming_app.app.test_client().get("/"))

    def test_the_fallback_is_not_cached(self):
        # Ist die Datei wieder da, gilt sofort wieder der echte Stand -- der
        # Rueckfallwert darf nicht fuer STATE_CACHE_SECONDS haengen bleiben.
        self.enable_access_control()
        self.assertTrue(streaming_app.access_control_enabled())
        self.db_path.unlink()
        streaming_app.invalidate_access_setting_cache()
        self.assertTrue(streaming_app.access_control_enabled())

        # Datenbank kommt zurueck, diesmal mit ausgeschaltetem Schutz. Bewusst
        # direkt geschrieben: write_app_setting() wuerde den Cache verwerfen und
        # damit die eigentliche Frage dieses Tests umgehen.
        streaming_app.db_ready = False
        streaming_app.init_db()
        with streaming_app.connect_db() as conn:
            with conn:
                conn.execute(
                    "INSERT INTO app_settings(key, value) VALUES(?, '0')",
                    (streaming_app.ACCESS_SETTING_KEY,),
                )

        self.assertFalse(streaming_app.access_control_enabled())
        self.assert_default_page(streaming_app.app.test_client().get("/"))

    def test_an_instance_that_never_saw_the_protection_stays_open(self):
        # Gegenprobe zur Rueckfallebene und die eigentliche Anforderung: wer den
        # Schutz nie eingeschaltet hat, wird von einem Datenbank-Schluckauf
        # nicht ausgesperrt.
        self.assert_default_page(self.client.get("/"))
        self.assertFalse(self.db_path.exists())
        streaming_app.invalidate_access_setting_cache()

        self.assertFalse(streaming_app.access_control_enabled())
        self.assert_default_page(streaming_app.app.test_client().get("/"))

    def test_a_regularly_switched_off_protection_stays_off(self):
        # Ausschalten schreibt eine '0'; der zuletzt bekannte Stand ist damit
        # "aus" und bleibt es auch ohne Datenbank.
        self.enable_access_control()
        self.assertTrue(streaming_app.access_control_enabled())
        streaming_app.write_app_setting(streaming_app.ACCESS_SETTING_KEY, "0")
        self.assertFalse(streaming_app.access_control_enabled())

        self.db_path.unlink()
        streaming_app.invalidate_access_setting_cache()

        self.assertFalse(streaming_app.access_control_enabled())
        self.assert_default_page(streaming_app.app.test_client().get("/"))

    def test_an_unreadable_database_does_not_lock_out_an_open_instance(self):
        self.assert_default_page(self.client.get("/"))
        streaming_app.write_app_setting(streaming_app.ACCESS_SETTING_KEY, "0")
        streaming_app.invalidate_access_setting_cache()

        with patch.object(
            streaming_app,
            "read_app_setting",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            self.assertFalse(streaming_app.access_control_enabled())
            self.assert_default_page(streaming_app.app.test_client().get("/"))


class AccessSettingCacheTests(AccessControlTestBase):
    """Der Kurzzeit-Cache der Einstellung haelt '/' vom Datenbankzugriff frei,
    ohne das Umschalten im eigenen Prozess zu verzoegern."""

    def setUp(self):
        super().setUp()
        # Lange Cache-Zeit: der Cache soll hier greifen, nicht nebenbei
        # ablaufen.
        self.patch_app(STATE_CACHE_SECONDS=3600)
        # Eine Datenbank mit ausgeschaltetem Schutz -- nur dann wird der Wert
        # ueberhaupt zwischengespeichert und der Cache damit pruefbar.
        streaming_app.write_app_setting(streaming_app.ACCESS_SETTING_KEY, "0")

    def test_second_request_reads_the_setting_from_the_cache(self):
        with patch.object(
            streaming_app,
            "read_app_setting",
            wraps=streaming_app.read_app_setting,
        ) as read_setting:
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(read_setting.call_count, 1)

            self.assertEqual(self.client.get("/").status_code, 200)

            # Bei Sendungsbeginn treffen alle Zuschauer gleichzeitig ein: der
            # zweite Aufruf darf die Einstellung nicht erneut lesen.
            self.assertEqual(read_setting.call_count, 1)

    def test_second_request_opens_no_further_database_connection(self):
        with patch.object(
            streaming_app.sqlite3, "connect", wraps=sqlite3.connect
        ) as connect:
            self.assertEqual(self.client.get("/").status_code, 200)
            after_first = connect.call_count
            self.assertEqual(self.client.get("/").status_code, 200)

            self.assertEqual(connect.call_count, after_first)

    def test_switching_on_takes_effect_immediately_in_the_same_process(self):
        self.login_admin()
        visitor = streaming_app.app.test_client()
        # Fuellt den Cache mit "aus".
        self.assert_default_page(visitor.get("/"))

        self.client.post("/api/access/enabled", json={"enabled": True})

        # Der umschaltende Prozess ist sofort aktuell -- nicht erst nach Ablauf
        # von STATE_CACHE_SECONDS.
        self.assert_locked_page(visitor.get("/"))

    def test_switching_off_takes_effect_immediately_in_the_same_process(self):
        self.login_admin()
        self.enable_access_control()
        visitor = streaming_app.app.test_client()
        # Fuellt den Cache mit "an".
        self.assert_locked_page(visitor.get("/"))

        self.client.post("/api/access/enabled", json={"enabled": False})

        self.assert_default_page(visitor.get("/"))

    def test_the_admin_status_reflects_a_fresh_switch(self):
        self.login_admin()
        # Fuellt den Cache mit "aus".
        self.assertFalse(self.client.get("/api/access").get_json()["enabled"])

        self.client.post("/api/access/enabled", json={"enabled": True})

        self.assertTrue(self.client.get("/api/access").get_json()["enabled"])


class AccessLockedPageTests(AccessControlTestBase):
    """Bei aktivem Schutz ist '/' ohne gueltiges Cookie gesperrt."""

    def setUp(self):
        super().setUp()
        self.enable_access_control()

    def test_index_is_locked_without_a_cookie(self):
        self.assert_locked_page(self.client.get("/"))

    def test_locked_page_hides_the_custom_start_page(self):
        # Der Schutz muss VOR dem Rendern der Custom-Seite greifen.
        self.activate_custom_page(self.custom_page_html())

        self.assert_locked_page(self.client.get("/"))

    def test_locked_page_is_never_cached(self):
        response = self.client.get("/")

        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    def test_access_page_shows_the_form(self):
        response = self.client.get("/access")

        self.assertEqual(response.status_code, 403)
        self.assertIn('name="token"', response.get_data(as_text=True))


class AccessRedemptionTests(AccessControlTestBase):
    """Freischaltung ueber den geheimen Link."""

    def setUp(self):
        super().setUp()
        self.enable_access_control()
        self.token = "geheimer-zugangscode"
        self.token_id = self.insert_token(self.token, label="Hochzeit")

    def test_valid_token_redirects_to_index_and_sets_the_cookie(self):
        response = self.client.get("/access/%s" % self.token)

        self.assertEqual(response.status_code, 302)
        # Der Token darf nicht in der Adresszeile stehen bleiben -- sonst
        # leakt er ueber Referer, Screenshots und Verlauf.
        self.assertEqual(response.headers["Location"], "/")
        self.assertNotIn(self.token, response.headers["Location"])
        cookie = self.cookie_header(response, streaming_app.ACCESS_COOKIE_NAME)
        self.assertTrue(cookie)
        # Auch im Cookie steht nur die Kennung, nie der Token selbst.
        self.assertNotIn(self.token, cookie)

    def test_index_is_open_after_redemption(self):
        self.client.get("/access/%s" % self.token)

        self.assert_default_page(self.client.get("/"))

    def test_query_parameter_redeems_and_redirects(self):
        response = self.client.get("/?access=%s" % self.token)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        self.assert_default_page(self.client.get("/"))

    def test_form_submission_redeems_the_token(self):
        response = self.client.post("/access", data={"token": self.token})

        self.assertEqual(response.status_code, 302)
        self.assert_default_page(self.client.get("/"))

    def test_access_page_redirects_once_unlocked(self):
        self.client.get("/access/%s" % self.token)

        response = self.client.get("/access")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_cookie_attributes_protect_the_session(self):
        self.patch_app(APP_DEBUG=False)

        cookie = self.cookie_header(
            self.client.get("/access/%s" % self.token),
            streaming_app.ACCESS_COOKIE_NAME,
        )

        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Secure", cookie)

    def test_cookie_is_not_secure_in_debug_mode(self):
        # Ohne diese Ausnahme waere die lokale Entwicklung ueber http gesperrt.
        self.patch_app(APP_DEBUG=True)

        cookie = self.cookie_header(
            self.client.get("/access/%s" % self.token),
            streaming_app.ACCESS_COOKIE_NAME,
        )

        self.assertNotIn("Secure", cookie)

    def test_usage_counter_and_timestamp_are_updated(self):
        before = time.time()

        self.client.get("/access/%s" % self.token)
        self.client.get("/access/%s" % self.token)

        row = self.read_token_row(self.token_id)
        self.assertEqual(row["use_count"], 2)
        self.assertGreaterEqual(row["last_used_at"], before)

    def test_failed_redemption_does_not_count(self):
        self.client.get("/access/falscher-code")

        self.assertEqual(self.read_token_row(self.token_id)["use_count"], 0)


class AccessAlreadyAllowedTests(AccessControlTestBase):
    """Ein falsches '?access=' darf niemanden aussperren, der ohnehin
    hineindarf.

    Der Parameter steht im Verlauf und in alten Links: mitten in der
    Uebertragung darf er einen freigeschalteten Gast oder den angemeldeten
    Admin nicht auf die Sperrseite werfen."""

    def setUp(self):
        super().setUp()
        self.enable_access_control()
        self.insert_token("geheimer-code")

    def test_wrong_parameter_keeps_an_unlocked_visitor_inside(self):
        self.client.get("/access/geheimer-code")

        self.assert_default_page(self.client.get("/?access=falscher-code"))

    def test_wrong_parameter_keeps_the_access_cookie(self):
        self.client.get("/access/geheimer-code")
        before = self.client.get_cookie(streaming_app.ACCESS_COOKIE_NAME)

        response = self.client.get("/?access=falscher-code")

        self.assertEqual(response.status_code, 200)
        after = self.client.get_cookie(streaming_app.ACCESS_COOKIE_NAME)
        self.assertIsNotNone(after)
        self.assertEqual(after.value, before.value)

    def test_wrong_parameter_does_not_lock_out_the_admin(self):
        self.login_admin()

        self.assert_default_page(self.client.get("/?access=falscher-code"))

    def test_wrong_parameter_still_locks_out_a_stranger(self):
        # Gegenprobe: ohne Cookie und ohne Admin-Sitzung bleibt es bei der
        # Sperrseite.
        self.assert_locked_page(
            self.client.get("/?access=falscher-code"),
            "Der Zugangscode ist ungültig.",
        )

    def test_valid_parameter_serves_the_page_for_an_unlocked_visitor(self):
        # Wer schon drin ist, bekommt die Seite direkt -- kein zweiter Umweg
        # ueber die Freischaltung.
        self.client.get("/access/geheimer-code")

        response = self.client.get("/?access=geheimer-code")

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.PLAYER_MARKER, response.get_data(as_text=True))


class AccessInvalidTokenTests(AccessControlTestBase):
    """Ungueltige, widerrufene und abgelaufene Token gewaehren keinen Zugang."""

    def setUp(self):
        super().setUp()
        self.enable_access_control()

    def test_unknown_token_is_rejected(self):
        self.insert_token("richtiger-code")

        self.assert_locked_page(
            self.client.get("/access/falscher-code"),
            "Der Zugangscode ist ungültig.",
        )
        self.assert_locked_page(self.client.get("/"))

    def test_empty_token_is_rejected(self):
        self.assert_locked_page(
            self.client.post("/access", data={"token": "   "}),
            "Der Zugangscode ist ungültig.",
        )

    def test_revoked_token_is_rejected(self):
        self.insert_token("widerrufener-code", revoked=1)

        self.assert_locked_page(
            self.client.get("/access/widerrufener-code"),
            "Dieser Zugangslink wurde widerrufen.",
        )
        self.assert_locked_page(self.client.get("/"))

    def test_expired_token_is_rejected(self):
        self.insert_token("alter-code", expires_at=time.time() - 60)

        self.assert_locked_page(
            self.client.get("/access/alter-code"),
            "Dieser Zugangslink ist abgelaufen.",
        )

    def test_future_expiry_still_works(self):
        self.insert_token("gueltiger-code", expires_at=time.time() + 3600)

        self.client.get("/access/gueltiger-code")

        self.assert_default_page(self.client.get("/"))

    def test_prefix_of_a_valid_token_is_rejected(self):
        self.insert_token("geheimer-zugangscode")

        self.assert_locked_page(self.client.get("/access/geheimer"))

    def test_revocation_invalidates_an_issued_cookie(self):
        token_id = self.insert_token("geheimer-code")
        self.client.get("/access/geheimer-code")
        self.assert_default_page(self.client.get("/"))

        with streaming_app.connect_db() as conn:
            with conn:
                conn.execute(
                    "UPDATE access_tokens SET revoked = 1 WHERE id = ?",
                    (token_id,),
                )

        self.assert_locked_page(self.client.get("/"))

    def test_expiry_invalidates_an_issued_cookie(self):
        token_id = self.insert_token("geheimer-code", expires_at=time.time() + 3600)
        self.client.get("/access/geheimer-code")
        self.assert_default_page(self.client.get("/"))

        with streaming_app.connect_db() as conn:
            with conn:
                conn.execute(
                    "UPDATE access_tokens SET expires_at = ? WHERE id = ?",
                    (time.time() - 1, token_id),
                )

        self.assert_locked_page(self.client.get("/"))


class AccessCookieSignatureTests(AccessControlTestBase):
    """Das Zugangs-Cookie ist signiert und nicht faelschbar."""

    FOREIGN_SECRET = "ein-voellig-anderer-geheimer-schluessel"

    def setUp(self):
        super().setUp()
        self.enable_access_control()
        self.token_id = self.insert_token("geheimer-code")

    def signed_cookie(self, secret, salt, payload):
        return URLSafeTimedSerializer(secret, salt=salt).dumps(payload)

    def set_access_cookie(self, value):
        self.client.set_cookie(streaming_app.ACCESS_COOKIE_NAME, value)

    def test_tampered_cookie_is_rejected(self):
        self.client.get("/access/geheimer-code")
        stored = self.client.get_cookie(streaming_app.ACCESS_COOKIE_NAME)
        self.assertIsNotNone(stored)

        # Bewusst am ANFANG manipulieren, also im Nutzdatenteil. Die letzten
        # Zeichen der Signatur tragen Fuellbits, die beim Base64-Dekodieren
        # wegfallen -- ein Tausch genau dort bleibt in etwa acht Prozent der
        # Faelle gueltig und machte diesen Test unzuverlaessig.
        self.set_access_cookie(
            ("A" if stored.value[0] != "A" else "B") + stored.value[1:]
        )

        self.assert_locked_page(self.client.get("/"))

    def test_cookie_from_a_foreign_secret_key_is_rejected(self):
        self.set_access_cookie(
            self.signed_cookie(
                self.FOREIGN_SECRET,
                streaming_app.ACCESS_COOKIE_SALT,
                {"tid": self.token_id, "src": streaming_app.ACCESS_DB_SOURCE},
            )
        )

        self.assert_locked_page(self.client.get("/"))

    def test_cookie_with_a_foreign_salt_is_rejected(self):
        # Eigener Salt: eine gueltige Flask-Session-Signatur oeffnet die Seite
        # nicht.
        self.set_access_cookie(
            self.signed_cookie(
                streaming_app.app.config["SECRET_KEY"],
                "irgendein-anderer-salt",
                {"tid": self.token_id, "src": streaming_app.ACCESS_DB_SOURCE},
            )
        )

        self.assert_locked_page(self.client.get("/"))

    def test_correctly_signed_cookie_for_an_unknown_token_is_rejected(self):
        self.set_access_cookie(
            self.signed_cookie(
                streaming_app.app.config["SECRET_KEY"],
                streaming_app.ACCESS_COOKIE_SALT,
                {"tid": "gibt-es-nicht", "src": streaming_app.ACCESS_DB_SOURCE},
            )
        )

        self.assert_locked_page(self.client.get("/"))

    def test_plain_token_as_a_cookie_value_is_rejected(self):
        self.set_access_cookie("geheimer-code")

        self.assert_locked_page(self.client.get("/"))

    def test_cookie_older_than_the_maximum_age_is_rejected(self):
        # Ein korrekt signiertes, aber zu altes Cookie: der Zeitstempel liegt
        # jenseits von ACCESS_COOKIE_MAX_AGE (30 Tage).
        age = streaming_app.ACCESS_COOKIE_MAX_AGE + 60

        class AgedSigner(TimestampSigner):
            def get_timestamp(self):
                return int(super().get_timestamp()) - age

        serializer = URLSafeTimedSerializer(
            streaming_app.app.config["SECRET_KEY"],
            salt=streaming_app.ACCESS_COOKIE_SALT,
            signer=AgedSigner,
        )
        self.set_access_cookie(
            serializer.dumps({"tid": self.token_id, "src": streaming_app.ACCESS_DB_SOURCE})
        )

        self.assert_locked_page(self.client.get("/"))


class AccessEnvironmentTokenTests(AccessControlTestBase):
    """ACCESS_TOKENS aus der .env schaltet den Schutz ein und gilt zusaetzlich."""

    def setUp(self):
        super().setUp()
        self.patch_app(ACCESS_TOKENS=("env-code-eins", "env-code-zwei"))

    def test_environment_tokens_enable_the_protection(self):
        self.assertTrue(streaming_app.access_control_enabled())
        self.assert_locked_page(self.client.get("/"))

    def test_every_environment_token_works(self):
        for token in ("env-code-eins", "env-code-zwei"):
            with self.subTest(token=token):
                client = streaming_app.app.test_client()

                response = client.get("/access/%s" % token)

                self.assertEqual(response.status_code, 302)
                self.assert_default_page(client.get("/"))

    def test_environment_tokens_need_no_database(self):
        # Auf einer Instanz ohne state.db muss der .env-Weg trotzdem tragen.
        self.client.get("/access/env-code-eins")

        self.assert_default_page(self.client.get("/"))
        self.assertFalse(self.db_path.exists())

    def test_unknown_token_stays_locked(self):
        self.assert_locked_page(self.client.get("/access/env-code-drei"))

    def test_cookie_expires_when_the_environment_token_rotates(self):
        self.client.get("/access/env-code-eins")
        self.assert_default_page(self.client.get("/"))

        # Rotation der .env: die alten Token gelten nicht mehr.
        self.patch_app(ACCESS_TOKENS=("env-code-neu",))

        self.assert_locked_page(self.client.get("/"))

    def test_database_tokens_work_alongside_environment_tokens(self):
        self.insert_token("db-code")

        self.client.get("/access/db-code")

        self.assert_default_page(self.client.get("/"))

    def test_environment_tokens_cannot_be_revoked_over_the_api(self):
        self.login_admin()

        payload = self.client.get("/api/access").get_json()

        self.assertTrue(payload["env_tokens_active"])
        # Konfiguration als Code: die .env-Token tauchen in der Liste nicht auf.
        self.assertEqual(payload["tokens"], [])


class AccessUnprotectedRoutesTests(AccessControlTestBase):
    """Was bei aktivem Schutz erreichbar bleiben muss."""

    def setUp(self):
        super().setUp()
        # Keine Hintergrund-Threads in Tests: /status wuerde sonst den
        # Statistik- und Aufraeum-Thread starten.
        self.patch_app(state_task_started=True, maintenance_task_started=True)
        self.enable_access_control()

    def test_status_stays_public(self):
        response = self.client.get("/status")

        self.assertEqual(response.status_code, 200)
        self.assertIn("live", response.get_json())

    def test_audio_status_stays_public(self):
        response = self.client.get("/audio-status")

        self.assertEqual(response.status_code, 200)
        self.assertIn("live", response.get_json())

    def test_satellite_assignment_stays_public(self):
        # Daran haengen die Satelliten und der Player -- eigene Logik, keine
        # Sperrseite.
        response = self.client.get("/api/satellite/assign")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.LOCKED_MARKER, response.get_data(as_text=True))

    def test_admin_login_stays_reachable(self):
        self.patch_app(ADMIN_TOKEN="test-admin-token")

        response = self.client.get("/admin")

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.ADMIN_LOGIN_MARKER, response.get_data(as_text=True))

    def test_admin_page_stays_reachable(self):
        self.login_admin()

        response = self.client.get("/admin")

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.ADMIN_MARKER, response.get_data(as_text=True))

    def test_admin_session_bypasses_the_protection(self):
        self.login_admin()

        self.assert_default_page(self.client.get("/"))

    def test_admin_session_sees_the_custom_start_page(self):
        self.login_admin()
        self.activate_custom_page(self.custom_page_html())

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.CUSTOM_MARKER, response.get_data(as_text=True))

    def test_logged_out_admin_is_locked_again(self):
        self.login_admin()
        self.assert_default_page(self.client.get("/"))

        self.client.post("/admin/logout")

        self.assert_locked_page(self.client.get("/"))


class AccessAdminApiTests(AccessControlTestBase):
    """Die Admin-API rund um die Zugangslinks."""

    def test_api_rejects_anonymous_requests(self):
        self.patch_app(ADMIN_TOKEN="test-admin-token")
        token_id = self.insert_token("geheimer-code")
        anonymous = streaming_app.app.test_client()

        self.assertEqual(anonymous.get("/api/access").status_code, 403)
        self.assertEqual(
            anonymous.post("/api/access/enabled", json={"enabled": True}).status_code,
            403,
        )
        self.assertEqual(
            anonymous.post("/api/access/tokens", json={"label": "Test"}).status_code,
            403,
        )
        self.assertEqual(
            anonymous.delete("/api/access/tokens/%s" % token_id).status_code,
            403,
        )
        # Nichts davon darf etwas veraendert haben.
        self.assertFalse(streaming_app.access_control_enabled())
        self.assertEqual(self.read_token_row(token_id)["revoked"], 0)
        with streaming_app.connect_db() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0],
                1,
            )

    def test_status_reports_the_current_state(self):
        self.login_admin()
        self.insert_token("geheimer-code", label="Hochzeit")

        payload = self.client.get("/api/access").get_json()

        self.assertFalse(payload["enabled"])
        self.assertFalse(payload["env_tokens_active"])
        self.assertEqual(len(payload["tokens"]), 1)
        self.assertEqual(payload["tokens"][0]["label"], "Hochzeit")
        self.assertEqual(payload["tokens"][0]["token"], "geheimer-code")
        self.assertTrue(payload["tokens"][0]["active"])

    def test_enabled_route_switches_the_protection(self):
        self.login_admin()
        visitor = streaming_app.app.test_client()

        response = self.client.post("/api/access/enabled", json={"enabled": True})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["enabled"])
        self.assert_locked_page(visitor.get("/"))

        response = self.client.post("/api/access/enabled", json={"enabled": False})

        self.assertFalse(response.get_json()["enabled"])
        self.assert_default_page(visitor.get("/"))

    def test_enabled_route_rejects_invalid_payloads(self):
        self.login_admin()

        for payload in [{}, {"enabled": None}, {"anderes": True}]:
            with self.subTest(payload=payload):
                response = self.client.post("/api/access/enabled", json=payload)
                self.assertEqual(response.status_code, 400)

    def test_created_token_carries_the_invitation_url(self):
        self.login_admin()

        response = self.client.post(
            "/api/access/tokens",
            json={"label": "Hochzeit", "expires_at": None},
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "hochzeit.fecg-speyer.de",
            },
        )

        self.assertEqual(response.status_code, 200)
        created = response.get_json()["created"]
        self.assertEqual(created["label"], "Hochzeit")
        self.assertEqual(created["expires_at"], 0)
        self.assertTrue(created["active"])
        self.assertEqual(
            created["url"],
            "https://hochzeit.fecg-speyer.de/access/%s" % created["token"],
        )

    def test_created_token_opens_the_page(self):
        self.login_admin()
        self.client.post("/api/access/enabled", json={"enabled": True})

        created = self.client.post("/api/access/tokens", json={"label": ""}).get_json()["created"]
        visitor = streaming_app.app.test_client()
        self.assert_locked_page(visitor.get("/"))

        visitor.get("/access/%s" % created["token"])

        self.assert_default_page(visitor.get("/"))

    def test_created_token_honours_an_expiry(self):
        self.login_admin()
        expires_at = time.time() - 1

        created = self.client.post(
            "/api/access/tokens",
            json={"label": "abgelaufen", "expires_at": expires_at},
        ).get_json()["created"]

        self.assertAlmostEqual(created["expires_at"], expires_at, places=3)
        self.assertTrue(created["expired"])
        self.assertFalse(created["active"])

    def test_create_route_rejects_an_invalid_expiry(self):
        self.login_admin()

        response = self.client.post(
            "/api/access/tokens",
            json={"label": "", "expires_at": "uebermorgen"},
        )

        self.assertEqual(response.status_code, 400)

    def test_delete_route_revokes_the_token(self):
        self.login_admin()
        self.client.post("/api/access/enabled", json={"enabled": True})
        created = self.client.post("/api/access/tokens", json={"label": ""}).get_json()["created"]

        response = self.client.delete("/api/access/tokens/%s" % created["id"])

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["revoked"], created["id"])
        self.assertTrue(payload["tokens"][0]["revoked"])
        self.assertFalse(payload["tokens"][0]["active"])
        visitor = streaming_app.app.test_client()
        self.assert_locked_page(
            visitor.get("/access/%s" % created["token"]),
            "Dieser Zugangslink wurde widerrufen.",
        )

    def test_delete_route_reports_an_unknown_token(self):
        self.login_admin()

        response = self.client.delete("/api/access/tokens/gibt-es-nicht")

        self.assertEqual(response.status_code, 404)

    def test_api_responses_are_never_cached(self):
        # Die Nutzlast enthaelt die Zugangscodes im Klartext -- die haben in
        # keinem Cache und in keinem Proxy etwas verloren.
        self.login_admin()
        created = self.client.post("/api/access/tokens", json={"label": "Hochzeit"})
        token_id = created.get_json()["created"]["id"]
        responses = [
            ("POST /api/access/tokens", created),
            ("GET /api/access", self.client.get("/api/access")),
            (
                "POST /api/access/enabled",
                self.client.post("/api/access/enabled", json={"enabled": False}),
            ),
            (
                "DELETE /api/access/tokens",
                self.client.delete("/api/access/tokens/%s" % token_id),
            ),
        ]

        for route, response in responses:
            with self.subTest(route=route):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    def test_create_route_rejects_form_encoded_requests(self):
        # Ein Formular von einer fremden Seite kann nur diese drei
        # Content-Types setzen -- den JSON-Typ nicht. Der Rumpf ist hier
        # trotzdem gueltiges JSON: genau so sieht der Angriff aus, der ueber die
        # Sitzung eines angemeldeten Admins unbemerkt einen Zugangslink anlegen
        # wuerde. Entscheidend ist der Content-Type, nicht der Inhalt.
        self.login_admin()

        for content_type in (
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=abc",
            "text/plain",
        ):
            with self.subTest(content_type=content_type):
                response = self.client.post(
                    "/api/access/tokens",
                    data=json.dumps({"label": "Fremd"}),
                    content_type=content_type,
                )

                self.assertEqual(response.status_code, 400)

        streaming_app.init_db()
        with streaming_app.connect_db() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0],
                0,
            )


class AccessCustomAssetTests(AccessControlTestBase):
    """Die Dateien der Custom-Seite duerfen den Zugangsschutz nicht umgehen.

    nginx sperrt den Direktabruf unter /data/custom/. Flask liefert dieselben
    Bytes unter /custom/style.css und /custom/script.js aus -- ohne Pruefung
    waere das eine zweite, offene Tuer zum selben Inhalt."""

    ASSET_ROUTES = (
        ("/custom/style.css", "custom.css", "body{--marker:1}"),
        ("/custom/script.js", "custom.js", "/* MARKER */"),
    )

    def setUp(self):
        super().setUp()
        for _, filename, content in self.ASSET_ROUTES:
            self.write_asset(filename, content)

    def test_assets_stay_public_while_access_control_is_off(self):
        # Rueckwaertskompatibilitaet: ohne Zugangsschutz aendert sich nichts.
        for route, _, content in self.ASSET_ROUTES:
            with self.subTest(route=route):
                response = self.client.get(route)

                self.assertEqual(response.status_code, 200)
                self.assertIn(content, response.get_data(as_text=True))

    def test_assets_are_locked_for_strangers(self):
        self.enable_access_control()

        for route, _, content in self.ASSET_ROUTES:
            with self.subTest(route=route):
                response = self.client.get(route)

                self.assertEqual(response.status_code, 403)
                self.assertNotIn(content, response.get_data(as_text=True))

    def test_assets_stay_available_after_redemption(self):
        self.enable_access_control()
        token = "geheimer-zugangscode"
        self.insert_token(token)
        self.client.get("/access/%s" % token)

        for route, _, content in self.ASSET_ROUTES:
            with self.subTest(route=route):
                response = self.client.get(route)

                self.assertEqual(response.status_code, 200)
                self.assertIn(content, response.get_data(as_text=True))

    def test_admin_session_reaches_the_assets(self):
        self.enable_access_control()
        self.login_admin()

        for route, _, content in self.ASSET_ROUTES:
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 200)


if __name__ == "__main__":
    unittest.main()
