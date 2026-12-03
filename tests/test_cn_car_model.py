"""The two official ZIPs load in an isolated frame and the Overview can fall back to 2D."""
import hashlib
import sqlite3
from contextlib import nullcontext
from io import BytesIO
from urllib.parse import parse_qsl, urlsplit
from zipfile import ZipFile

import pytest

import mate_api
import cn_car_model


def _package(*, works=True, color_code=25, themes=None):
    def archive(files):
        data = BytesIO()
        with ZipFile(data, "w") as package:
            for name, body in files.items():
                package.writestr(name, body)
        return cn_car_model._open_package(data.getvalue())

    script = """window.newInit = async (model, app) => {
      const { width, height, inland } = JSON.parse(app);
      const { carType, carTypeCode, colorCode, theme } = JSON.parse(model);
      const selectPaint = row => row.id_TSP===colorCode;
      if (!width || !height || inland !== 0 || carType !== 'B05'
          || ![{id_TSP: 3}, {id_TSP: 4}, {id_TSP: 5}, {id_TSP: 9}, {id_TSP: 11}, {id_TSP: 25},
               {id_TSP: 26}].some(selectPaint)) return;
      if (carTypeCode === '605Pro') throw new Error('trim unavailable');
      document.body.dataset.model = carTypeCode + ':' + colorCode;
      // SwitchTheme is supported by this renderer fixture.
      if (theme?.startsWith('blob:')) document.body.dataset.theme = 'loaded';
      const canvas = document.createElement('canvas');
      window.viewer = {
        scene: { children: [{isMesh: true, visible: true}], background: 'opaque' },
        camera: {},
        renderer: {
          domElement: canvas,
          render: () => canvas.getContext('2d').fillRect(10, 10, 25, 25),
          setClearColor: (_, alpha) => { document.body.dataset.alpha = alpha; },
        },
        frameState: { bg2D: {}, skyBox: {
          setDayOrNightImmediately: night => { document.body.dataset.sky = night ? 'night' : 'daytime'; },
        }},
      };
      const glow = {value: 1, clone() { return {...this}; },
        copy(other) { this.value = other.value; }, multiplyScalar(factor) { this.value *= factor; }};
      const charger = {charge() { document.body.dataset.cable = 'shown'; },
        uncharge() { document.body.dataset.cable = 'hidden'; },
        lineMaterial: {uniforms: {additiveColor: {value: glow}, charging: {value: .7}}}};
      window.car = {__charger__: charger};
      const worker = new Worker('./FBX.worker.js');
      const starter = await fetch('./Lafa5_2026/Lafa5_2026_starter_car.fbx');
      if (await starter.text() !== 'starter') throw new Error('missing starter geometry');
      worker.onmessage = ({data}) => {
        if (data !== 'model') return;
        window.prompt('onFullCarLoaded');
        charger.chargeAnim = {};
        charger.onloaded?.();
      };
      worker.postMessage('./Lafa5_2026/Lafa5_2026_full_car.fbx');
    };""" if works else "window.newInit = () => { throw new Error('renderer test failure'); };"
    renderer = archive({
        "index.html": '<!doctype html><html><head><script src="index.js"></script></head><body></body></html>',
        "index.js": script,
        "FBX.worker.js": "onmessage = async e => postMessage(await (await fetch(e.data)).text());",
        "textures/skybox_daytime.jpg": "day",
        "textures/skybox_night.jpg": "night",
    })
    assets = archive({
        "model.txt": "model",
        "Lafa5_2026/Lafa5_2026_starter_car.fbx": "starter",
        "Lafa5_2026/Lafa5_2026_full_car.fbx": "model",
        "untrusted.html": "<script>top.bad = true</script>",
        "Lafa5_2026/Lafa5_2026_CarPaintConfig.csv":
            "id,Desc,id_TSP\n12,星河银,3\n1,Gray,9\n13,Missing,\n14,曦露紫,5\n21,大地棕,25\n"
            "20,秋月黄,26\n15,漫宇蓝,4\n16,摩卡粉,11\n",
        "Lafa5_2026/Lafa5_2026_0_0_0_515Max.csv": "trim",
        "Lafa5_2026/Lafa5_2026_0_0_0_605Max.csv": "trim",
        "Lafa5_2026/Lafa5_2026_0_0_0_605Pro.csv": "trim",
        "Lafa5_2026/Lafa5_2026_1_0_0_export.csv": "trim",
    })
    config = {"carType": "B05", "alias": "Lafa5", "carTypeCode": "515Max", "year": 2026,
              "colorCode": color_code, "rudder": 0}
    return cn_car_model.ModelPackage(renderer, assets, config, vehicle_paint_id=12, themes=themes or {})


def _theme_package(downloads):
    from PIL import Image

    png = BytesIO()
    Image.new("RGB", (10, 20), "navy").save(png, "PNG")
    archive = BytesIO()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("resource/lpcar_pic_3d_bg.png", png.getvalue())
        bundle.writestr("resource/other.png", b"not served")
    payload = archive.getvalue()

    def download(url, *, limit):
        downloads.append(url)
        return payload

    catalog = {"data": {"list": [
        {"themeId": theme_id, "name": name,
         "resource": {"resourcePkg": f"fixture-{theme_id}", "fileMd5": hashlib.md5(payload).hexdigest()}}
        for theme_id, name in (("7", "雾川雪镜"), ("5", "余晖石筑"), ("8", "晴空广场"), ("99", "Other"))
    ]}}
    return cn_car_model._theme_backgrounds(catalog, download)


@pytest.mark.parametrize("code, expected", [(25, 25), (None, 3), (99, 3), (0, 3)])
def test_default_paint_prefers_a_valid_renderer_code(code, expected):
    page = _package(color_code=code).render()
    assert f'"colorCode": {expected},'.encode() in page


def test_package_tickets_are_scoped_and_expire():
    now = [0]
    calls = []
    package = _package()

    def load(account, vin):
        calls.append((account, vin))
        return package if vin == "car-a" else None

    cache = cn_car_model.CarModelCache(load, lambda: now[0])
    ticket = cache.open("account-a", "CAR-A")
    assert cache.open("account-a", "car-a") == ticket
    assert cache.find("account-a", ticket) is package
    assert cache.find("account-b", ticket) is None
    assert not cache.open("account-a", "CAR-B")
    assert not cache.open("account-a", "CAR-B")
    assert calls == [("account-a", "car-a"), ("account-a", "car-b")]
    now[0] += cn_car_model.CACHE_SECONDS
    assert cache.find("account-a", ticket) is None
    assert cache.open("account-a", "CAR-A") != ticket
    cache.clear()
    assert cache.find("account-a", ticket) is None


def test_model_metadata_and_zip_use_the_cars_signed_gateway_requests(monkeypatch):
    import cn_backend
    from leapmotor_cloud.mate_compat import Vehicle

    calls = []

    def transport(method, url, headers, body=None, form=False, *, zip_limit=0):
        parts = urlsplit(url)
        assert method == "GET" and parts.hostname == "appgateway.leapmotor.com"
        assert headers["carvin"] == "SYNTHETIC" and headers["token"] == "gateway-token"
        assert headers["XFX-CDN-CROSS-NODE"] == "account-token"
        query = dict(parse_qsl(parts.query))
        signature = query.pop("signStr")
        signed = dict(query, token="account-token")
        expected = hashlib.md5("".join(signed[key] for key in sorted(signed)).encode()).hexdigest()[8:24]
        assert signature == expected
        calls.append((parts.path, query, zip_limit))
        if zip_limit:
            return b"PK\x03\x04test-zip"
        return {"code": 0, "data": {"h5Key": "renderer", "srcKey": "assets"}}

    client = cn_backend.ChinaAPIClient(transport=transport)
    car = Vehicle("SYNTHETIC", "B05", False)
    client._vehicles = {car.vin.lower(): car}
    client._p.session.token = "account-token"
    client._p.session.car_token = "gateway-token"
    client._p.session.hkdf_key_hex = "12" * 32
    monkeypatch.setattr(client, "_locked", nullcontext)
    monkeypatch.setattr(client, "_restore", lambda: True)
    monkeypatch.setattr(client, "_ensure_fresh", lambda: None)
    monkeypatch.setattr(cn_backend, "http_request", transport)
    monkeypatch.setattr(cn_backend, "get_setting", lambda key, default="": default)

    data = client.get_car_model(car)["data"]
    assert client.download_car_model_package(car, data["h5Key"], limit=4096).startswith(b"PK")
    assert [path.rsplit("carpicture/", 1)[1] for path, _, _ in calls] == ["3d/key", "key/package"]
    assert calls[0][1]["vin"] == calls[0][1]["carvin"] == car.vin
    assert calls[0][1]["osVersion"] == "136.0.7103.125"
    assert calls[1][1]["key"] == "renderer" and calls[1][2] == 4096


@pytest.fixture
def web_model(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import main
    from web_in_a_browser import seed_database

    db = tmp_path / "model.db"
    seed_database(db, "SYNTHETIC-A", [
        ("INSERT INTO vehicles (id, vin, car_type) VALUES (2, 'SYNTHETIC-B', 'B05')", ()),
        ("INSERT INTO settings (key, value) VALUES ('leapmotor_user', 'synthetic-account')", ()),
        ("INSERT INTO positions (vehicle_id, recorded_at, soc, gear, speed_kmh, is_locked, windows_open)"
         " VALUES (1, '2026-11-23T08:00:00+00:00', 65, 'P', 0, 1, 0)", ()),
    ])
    monkeypatch.setenv("MATE_MARKET", "CN")
    monkeypatch.setattr(main.db_reader, "DB_PATH", str(db))
    package = [_package(themes=_theme_package([]))]
    calls = []

    def load(account, vin):
        calls.append((account, vin))
        return package[0]

    monkeypatch.setattr(cn_car_model, "cache", cn_car_model.CarModelCache(load))
    monkeypatch.setattr(main.command_client, "get_car_picture", lambda **_: None)
    monkeypatch.setattr(main.command_client, "get_fresh_signals", lambda _: None)
    with TestClient(main.app) as client:
        yield client, package, calls


def test_browser_updates_the_official_charge_effect_without_reloading(web_model):
    import main
    from web_in_a_browser import chromium

    client, _, calls = web_model
    sync_api = pytest.importorskip("playwright.sync_api")
    pw, browser = chromium(sync_api)
    try:
        page = browser.new_page()

        def serve(route):
            url = route.request.url.removeprefix("http://testserver")
            response = client.request(route.request.method, url)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        def set_charge_state(code):
            with sqlite3.connect(main.db_reader.DB_PATH) as db:
                db.execute("UPDATE positions SET market='CN', cn_charge_state=? WHERE vehicle_id=1", (code,))

        page.route("http://testserver/**", serve)
        set_charge_state(1)
        page.goto("http://testserver/")
        page.locator('[data-model-mode="3d"]').click()
        iframe = page.locator('iframe[data-model-ready]')
        iframe.evaluate("node => { node.dataset.testIdentity = 'original'; }")
        body = page.frame_locator('iframe[data-model-ready]').locator('body')
        sync_api.expect(body).to_have_attribute('data-cable', 'shown')
        material = 'window.car.__charger__.lineMaterial.uniforms'
        assert body.evaluate(f"() => {material}.charging.value") == 0.7

        for code, speed, glow, cable in [(6, 0, 0, 'shown'), (1, 0.7, 1, 'shown'), (0, 0, 0, 'hidden')]:
            set_charge_state(code)
            page.evaluate("htmx.ajax('GET', 'api/overview-hero', {target: '#hero-body', swap: 'innerHTML'})")
            page.wait_for_function("code => document.querySelector('[data-model-charge]').dataset.modelCharge"
                                   " === ({0:'off', 1:'charging', 6:'plugged'})[code]", arg=code)
            child = iframe.element_handle().content_frame()
            child.wait_for_function(f"expected => {material}.charging.value === expected", arg=speed)
            assert body.evaluate(f"() => {material}.additiveColor.value.value") == glow
            sync_api.expect(body).to_have_attribute('data-cable', cable)
            sync_api.expect(iframe).to_have_attribute('data-test-identity', 'original')

        assert len(calls) == 1
    finally:
        browser.close()
        pw.stop()


def test_ticket_is_issued_only_behind_app_auth(web_model, monkeypatch):
    import main

    client, _, calls = web_model
    monkeypatch.setattr(main.auth, "enabled", lambda: True)
    monkeypatch.setattr(main.auth, "valid", lambda cookie: cookie == "synthetic-session")
    assert client.post("/api/car-model/2").status_code == 401
    assert calls == []
    client.cookies.set(main.auth.COOKIE, "synthetic-session")
    assert client.post("/api/car-model/999").status_code == 404
    data = client.post("/api/car-model/2").json()
    ticket = data["ticket"]
    assert [option["id"] for option in data["variants"]] == ["", "605Max", "605Pro"]
    assert data["variants"][0]["label"] == "515Max"
    assert data["backgrounds"] == ["transparent", "daytime", "night", "theme-8", "theme-7", "theme-5"]
    assert data["backgroundLabels"] == {"theme-8": "晴空广场", "theme-7": "雾川雪镜", "theme-5": "余晖石筑"}
    assert data["variants"][0]["paints"] == [
        {"id": 12, "label": "星河银"}, {"id": 1, "label": "Gray"}, {"id": 14, "label": "曦露紫"},
        {"id": 21, "label": "风驰灰"}, {"id": 20, "label": "电掣黄"}, {"id": 15, "label": "星夜蓝"},
        {"id": 16, "label": "摩根粉"},
    ]
    assert data["variants"][0]["factoryPaints"] == [
        {"label": "液态银", "paint": None}, {"label": "电掣黄", "paint": 20},
        {"label": "风驰灰", "paint": 21}, {"label": "星夜蓝", "paint": 15},
        {"label": "摩根粉", "paint": 16}, {"label": "星河银", "paint": 12},
        {"label": "金属黑", "paint": None},
    ]
    assert "factoryPaints" not in data["variants"][1]
    assert calls == [("synthetic-account", "synthetic-b")]
    client.cookies.clear()
    root = cn_car_model.ASSET_PREFIX + ticket + "/"
    page = client.get(root + "index.html", params={"origin": "http://testserver"})
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == "private, no-store"
    assert "sandbox allow-scripts;" in page.headers["Content-Security-Policy"]
    assert "http://testserver" + root in page.headers["Content-Security-Policy"]
    assert '"colorCode": 25' in page.text
    custom = client.get(root + "index.html", params={"origin": "http://testserver", "variant": "605Max", "paint": 1})
    assert '"carTypeCode": "605Max"' in custom.text and '"colorCode": 9' in custom.text
    assert client.get(root + "index.html", params={"origin": "http://testserver", "paint": 13}).status_code == 404
    assert client.get(root + "index.html", params={"origin": "http://testserver", "variant": "export"}).status_code == 404
    assert client.get(root + "index.html", params={"origin": "http://testserver", "background": "unknown"}).status_code == 404
    assert client.get(root + "untrusted.html").headers["content-type"] == "application/octet-stream"
    assert client.get(root + "%2e%2e%2fmodel.txt").status_code == 404
    themed = client.get(root + "index.html", params={"origin": "http://testserver", "background": "theme-8"})
    assert '"./mate-themes/theme-8.png"' in themed.text
    assert "fixture-8" not in themed.text
    theme_asset = client.get(root + "mate-themes/theme-8.png")
    assert theme_asset.headers["Content-Type"] == "image/png"
    assert theme_asset.content.startswith(b"\x89PNG")
    assert client.get(root + "mate-themes/theme-99.png").status_code == 404
    assert client.get(root.replace(ticket, "x" * 32) + "index.js").status_code == 404
    asset = client.get(root + "model.txt")
    assert asset.content == b"model"
    assert asset.headers["Cache-Control"] == "private, no-cache"
    validator = {"If-None-Match": asset.headers["ETag"]}
    cached = client.get(root + "model.txt", headers=validator)
    assert cached.status_code == 304 and not cached.content
    assert cached.headers["ETag"] == asset.headers["ETag"]
    main.db_reader.set_setting("leapmotor_user", "another-account")
    assert client.get(root + "model.txt", headers=validator).status_code == 404


def test_official_theme_download_is_lazy_cached_and_validated():
    downloads = []
    themes = _theme_package(downloads)
    package = _package(themes=themes)
    assert package.render(background="theme-5") and not downloads
    content, mime, etag = package.read_asset("mate-themes/theme-5.png", "")
    assert content.startswith(b"\x89PNG") and mime == "image/png"
    assert package.read_asset("mate-themes/theme-5.png", etag) == (None, mime, etag)
    assert downloads == ["fixture-5"]
    themes["theme-7"].checksum = "wrong"
    assert package.read_asset("mate-themes/theme-7.png", "") is None
    assert package.read_asset("mate-themes/theme-7.png", "") is None
    assert downloads == ["fixture-5", "fixture-7"]


@pytest.mark.parametrize("width", [390, 1440])
def test_browser_switches_and_keeps_the_frame_during_a_hero_refresh(web_model, width):
    from web_in_a_browser import chromium

    client, package, calls = web_model
    sync_api = pytest.importorskip("playwright.sync_api")
    pw, browser = chromium(sync_api)
    try:
        context = browser.new_context(viewport={"width": width, "height": 900})
        page = context.new_page()
        model_requests = []

        def serve(route):
            url = route.request.url.removeprefix("http://testserver")
            if url.startswith(("/api/car-model/", "/api/car-model-assets/")):
                model_requests.append(url)
            response = client.request(route.request.method, url)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", serve)
        page.goto("http://testserver/")
        if width > 1000:
            page.locator("#status-card").evaluate("node => { node.style.minHeight = '520px'; }")

        def horizontally_centered(selector):
            return page.locator(selector).evaluate("""node => {
                const bounds = node.getBoundingClientRect();
                const card = node.closest('#hero-card').getBoundingClientRect();
                return Math.abs((bounds.left + bounds.right) - (card.left + card.right)) < 2;
            }""")

        two_d = page.locator('[data-model-mode="2d"]')
        three_d = page.locator('[data-model-mode="3d"]')
        sync_api.expect(two_d).to_have_attribute("aria-pressed", "true")
        assert horizontally_centered("[data-model-controls] [role=group]")
        assert horizontally_centered("#hero-cmds")
        assert calls == []
        expand = page.locator("[data-model-expand]")
        sync_api.expect(expand).to_be_hidden()
        three_d.click()
        sync_api.expect(three_d).to_have_attribute("aria-pressed", "true")
        frame = page.locator("[data-model-viewport] iframe")
        sync_api.expect(frame).to_have_attribute("data-model-ready", "")
        assert page.locator("[data-model-appearance] summary").evaluate("""node => {
            const button = node.getBoundingClientRect();
            const header = node.closest('[data-model-controls]');
            const switcher = header.querySelector('[role=group]').getBoundingClientRect();
            return Math.abs(button.right - header.getBoundingClientRect().right) < 1
                && (button.left >= switcher.right || button.top >= switcher.bottom);
        }""")
        assert frame.bounding_box() == page.locator("[data-hero-image]").bounding_box()
        status_bounds = page.locator("[data-hero-status]").bounding_box()
        assert status_bounds["y"] + status_bounds["height"] <= frame.bounding_box()["y"] + 1
        assert page.locator("[data-hero-footer]").evaluate("""node =>
            Math.abs(node.getBoundingClientRect().bottom -
                node.closest('[data-model-stage]').getBoundingClientRect().bottom) < 1
        """)
        frame.evaluate("node => { node.dataset.testIdentity = 'original'; }")
        model_view = page.locator("[data-model-viewport]")
        request_count = len(model_requests)
        expand.click()
        sync_api.expect(page.locator("[data-model-viewport]:modal")).to_be_visible()
        expanded = model_view.bounding_box()
        assert 450 < expanded["height"] < 540
        assert abs(expanded["x"] + expanded["width"] / 2 - width / 2) <= 1
        sync_api.expect(frame).to_have_attribute("data-test-identity", "original")
        page.keyboard.press("Escape")
        sync_api.expect(page.locator("[data-model-viewport]:modal")).to_have_count(0)
        sync_api.expect(expand).to_be_focused()
        assert frame.bounding_box() == page.locator("[data-hero-image]").bounding_box()
        expand.click()
        page.locator("[data-model-collapse]").click()
        sync_api.expect(page.locator("[data-model-viewport]:modal")).to_have_count(0)
        assert len(model_requests) == request_count
        with page.expect_response("**/api/overview-hero"), page.expect_response("**/api/status-card"):
            page.locator('[hx-post="api/refresh?overview=1"]:visible').first.click()
        sync_api.expect(frame).to_have_attribute("data-test-identity", "original")
        body = page.frame_locator("iframe[data-model-ready]").locator("body")
        sync_api.expect(body).to_have_attribute("data-alpha", "0")
        sync_api.expect(body).to_have_attribute("data-model", "515Max:25")
        page.locator("[data-model-appearance] summary").click()
        sync_api.expect(page.locator('select[name=variant] option[value=""]')).to_contain_text("515Max")
        factory = page.locator('select[name=paint] optgroup[label="原厂配置色"]')
        previews = page.locator('select[name=paint] optgroup[label="仅 3D 预览"]')
        sync_api.expect(factory.locator("option")).to_have_count(7)
        sync_api.expect(factory.get_by_text("液态银", exact=False)).to_be_disabled()
        sync_api.expect(factory.locator('option[value="21"]')).to_have_text("风驰灰")
        for name, renderer_id in [("电掣黄", 26), ("星夜蓝", 4), ("摩根粉", 11)]:
            page.locator("select[name=paint]").select_option(label=name)
            page.locator("[data-model-form] button[type=submit]").click()
            sync_api.expect(body).to_have_attribute("data-model", f"515Max:{renderer_id}")
        sync_api.expect(previews.locator('option[value="14"]')).to_have_text("曦露紫")
        page.locator("select[name=paint]").select_option(label="曦露紫")
        page.locator("[data-model-form] button[type=submit]").click()
        sync_api.expect(body).to_have_attribute("data-model", "515Max:5")
        page.locator("select[name=variant]").select_option("605Max")
        sync_api.expect(factory).to_have_count(0)
        page.locator("select[name=paint]").select_option("1")
        page.locator("select[name=background]").select_option("night")
        page.locator("[data-model-form] button[type=submit]").click()
        sync_api.expect(body).to_have_attribute("data-model", "605Max:9")
        sync_api.expect(body).to_have_attribute("data-sky", "night")
        page.locator("select[name=background]").select_option(label="晴空广场")
        page.locator("[data-model-form] button[type=submit]").click()
        sync_api.expect(body).to_have_attribute("data-theme", "loaded")
        page.locator("select[name=variant]").select_option("605Pro")
        page.locator("[data-model-form] button[type=submit]").click()
        status = page.locator("[data-model-status]")
        sync_api.expect(status).to_have_text(status.get_attribute("data-appearance-failed"))
        sync_api.expect(body).to_have_attribute("data-model", "605Max:9")
        page.locator("[data-model-form] button[type=reset]").click()
        sync_api.expect(body).to_have_attribute("data-model", "515Max:25")
        sync_api.expect(body).to_have_attribute("data-alpha", "0")
        assert calls == [("synthetic-account", "synthetic-a")]
        frame.evaluate("node => { node.dataset.testIdentity = 'reusable'; }")
        request_count = len(model_requests)
        two_d.click()
        sync_api.expect(expand).to_be_hidden()
        sync_api.expect(frame).to_be_hidden()
        assert frame.bounding_box() == page.locator("[data-hero-image]").bounding_box()
        sync_api.expect(frame).to_have_attribute("aria-hidden", "true")
        three_d.click()
        sync_api.expect(frame).to_be_visible()
        sync_api.expect(frame).to_have_attribute("data-test-identity", "reusable")
        sync_api.expect(body).to_have_attribute("data-model", "515Max:25")
        assert len(model_requests) == request_count
        page.wait_for_function("""JSON.parse(localStorage.getItem('mate-car-model-preview'))?.image
            .startsWith('data:image/png;base64,')""")
        assert sum(url.endswith("_car.fbx") for url in model_requests) == 2
        # A separate page gets no sessionStorage and a fresh server ticket.
        cn_car_model.cache.clear()
        new_tab = context.new_page()
        new_tab.route("http://testserver/**", serve)
        first_request = len(model_requests)
        pending_tab = []
        new_tab.route("**/api/car-model/1", lambda route: pending_tab.append(route))
        new_tab.goto("http://testserver/", wait_until="domcontentloaded")
        sync_api.expect(new_tab.locator("[data-model-preview]")).to_be_visible()
        sync_api.expect(new_tab.locator("[data-model-status]")).to_be_empty()
        sync_api.expect(new_tab.locator("[data-model-appearance] summary")).to_be_visible()
        assert len(pending_tab) == 1
        serve(pending_tab.pop())
        sync_api.expect(new_tab.locator("iframe[data-model-ready]")).to_be_visible()
        assert not any(url.endswith("_car.fbx") for url in model_requests[first_request:])
        new_tab.close()
        pending_reload = []
        page.route("**/api/car-model/1", lambda route: pending_reload.append(route))
        page.reload(wait_until="domcontentloaded")
        preview = page.locator("[data-model-preview]")
        sync_api.expect(preview).to_be_visible()
        sync_api.expect(three_d).to_have_attribute("aria-pressed", "true")
        sync_api.expect(two_d).to_have_attribute("aria-pressed", "false")
        sync_api.expect(status).to_be_empty()
        gear = page.locator("[data-model-appearance] summary")
        sync_api.expect(gear).to_be_visible()
        gear.click()
        sync_api.expect(page.locator('select[name=variant] option[value=""]')).to_contain_text("515Max")
        two_d.click()
        sync_api.expect(gear).to_be_hidden()
        three_d.click()
        sync_api.expect(preview).to_be_visible()
        sync_api.expect(gear).to_be_visible()
        sync_api.expect(status).to_be_empty()
        page.wait_for_function("document.querySelector('[data-model-preview]').naturalWidth > 0")
        assert len(pending_reload) == 1
        serve(pending_reload.pop())
        sync_api.expect(preview).to_be_hidden()
        sync_api.expect(body).to_have_attribute("data-model", "515Max:25")
        page.unroute("**/api/car-model/1")
        page.evaluate("""localStorage.setItem('mate-car-model-1-appearance',
            JSON.stringify({variant:'605Pro', paint:'', background:'transparent'}))""")
        page.reload()
        sync_api.expect(body).to_have_attribute("data-model", "515Max:25")
        sync_api.expect(three_d).to_have_attribute("aria-pressed", "true")
        two_d.click()
        sync_api.expect(frame).to_be_hidden()
        page.reload()
        cn_car_model.cache.clear()
        page.evaluate("localStorage.removeItem('mate-car-model-preview')")
        package[0] = _package(works=False)
        three_d.click()
        sync_api.expect(page.locator("[data-model-status]")).to_contain_text("3D")
        sync_api.expect(three_d).to_be_enabled()
        sync_api.expect(two_d).to_have_attribute("aria-pressed", "true")
        sync_api.expect(frame).to_have_count(0)
    finally:
        browser.close()
        pw.stop()
