"""Load the official CN WebGL renderer and its per-vehicle model assets on demand."""
import csv
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

log = logging.getLogger(__name__)
ASSET_PREFIX = "/api/car-model-assets/"
PACKAGE_LIMIT = 96 * 1024 * 1024
MEMBER_LIMIT = 48 * 1024 * 1024
ZIP_LIMIT = 384 * 1024 * 1024
CACHE_SECONDS = 900
RETRY_SECONDS = 300
THEME_PACKAGE_LIMIT = 12 * 1024 * 1024
THEME_IMAGE_LIMIT = 8 * 1024 * 1024
THEME_IDS = ("8", "7", "5")
ASSET_MIME = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".json": "application/json", ".wasm": "application/wasm", ".csv": "text/csv",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2",
}

# Leapmotor purchase catalog, 2026 Lafa5 515 Max (Lafa5-0010):
# https://carod-center.leapmotor.cn/vehicleProduct/getVehicleProductConfig?carType=Lafa5-251126-Lafa5-0010
LAFA5_515_MAX_FACTORY_PAINTS = ("液态银", "电掣黄", "风驰灰", "星夜蓝", "摩根粉", "星河银", "金属黑")
# The 2026 Lafa5 material table uses different names for these paint presets.
# Match both the material name and renderer ID before using the catalog name.
LAFA5_PAINT_LABELS = {
    ("25", "大地棕"): "风驰灰",
    ("26", "秋月黄"): "电掣黄",
    ("4", "漫宇蓝"): "星夜蓝",
    ("11", "摩卡粉"): "摩根粉",
}

def preview_key(vehicle, get_account):
    from api_backend import is_china

    vin = (vehicle or {}).get("vin")
    account = get_account() if vin and is_china() else ""
    if account:
        return hashlib.sha256(f"{account}\0{vin}".encode()).hexdigest()[:24]
    return ""


def _model_config(data, car):
    param = data.get("modelParam")
    if not isinstance(param, dict):
        param = {}

    def number(value, default=0):
        return int(value) if re.fullmatch(r"-?[0-9]{1,9}", str(value)) else default

    car_type = str(param.get("carType") or car.car_type)
    return {
        "carType": car_type,
        "year": number(param.get("year") or car.year),
        "carTypeCode": str(param.get("carTypeCode") or data.get("modelType") or ""),
        "colorCode": number(param.get("colorCode"), None),
        "roofColorCode": number(param.get("roofColorCode", param.get("roofColor"))),
        "seat": number(param.get("seat"), 5),
        "rudder": number(param.get("rudder")),
        "offset": 0,
        "radius": 7.2,
        "alias": {"B05": "Lafa5", "D21": "D99"}.get(car_type, car_type),
        "sdkVersion": "3.24.2.2",
        "licenseNumber": "",
        "theme": "default",
    }


def _open_package(payload):
    if len(payload) > PACKAGE_LIMIT:
        raise ValueError("Car model archive too large")
    archive = zipfile.ZipFile(BytesIO(payload))
    members = archive.infolist()
    if (len(members) > 10000 or sum(item.file_size for item in members) > ZIP_LIMIT
        or any(item.file_size > MEMBER_LIMIT for item in members)):
        raise ValueError("Car model contents too large")
    return archive


def _asset_family(config):
    alias = config["alias"]
    if alias == "Lafa5" and "ultra" in config["carTypeCode"].lower():
        alias = "Lafa5Ultra"
    return f'{alias}_{config["year"]}'


def _paint_options(assets, family, uses_tsp):
    try:
        paints = assets.read(f"{family}/{family}_CarPaintConfig.csv").decode("utf-8-sig")
    except (KeyError, UnicodeError):
        return {}
    options = {}
    for row in csv.DictReader(paints.splitlines()):
        paint = row.get("id_TSP" if uses_tsp else "id") or ""
        paint_id = row.get("id") or ""
        if re.fullmatch(r"[0-9]{1,8}", paint_id) and re.fullmatch(r"[0-9]{1,8}", paint):
            label = row.get("Desc") or paint_id
            if family == "Lafa5_2026" and uses_tsp:
                label = LAFA5_PAINT_LABELS.get((paint, label), label)
            options[int(paint_id)] = (int(paint), label)
    return options


@dataclass
class Appearance:
    config: dict
    label: str
    paints: dict


def _matches_etag(etag, if_none_match):
    return any(tag.strip().removeprefix("W/") in ("*", etag)
               for tag in if_none_match.split(","))


@dataclass
class ThemeBackground:
    label: str
    url: str = field(repr=False)
    checksum: str
    download: object = field(repr=False)
    _lock: object = field(default_factory=threading.Lock, init=False, repr=False)
    _retry_at: float = field(default=0, init=False)
    _cached: tuple | None = field(default=None, init=False, repr=False)

    def read(self, if_none_match):
        with self._lock:
            if self._cached is None and time.monotonic() >= self._retry_at:
                try:
                    self._cached = self._load()
                except Exception as error:
                    self._retry_at = time.monotonic() + RETRY_SECONDS
                    log.warning("CN car theme background unavailable (%s)", type(error).__name__)
            if self._cached is None:
                return None
            image, etag = self._cached
            return None if _matches_etag(etag, if_none_match) else image, "image/png", etag

    def _load(self):
        from PIL import Image

        payload = self.download(self.url, limit=THEME_PACKAGE_LIMIT)
        if self.checksum and hashlib.md5(payload).hexdigest() != self.checksum:
            raise ValueError("Car theme archive checksum mismatch")
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            member = archive.getinfo("resource/lpcar_pic_3d_bg.png")
            if member.file_size > THEME_IMAGE_LIMIT:
                raise ValueError("Car theme background too large")
            data = archive.read(member)
        with Image.open(BytesIO(data)) as image:
            if image.format != "PNG" or image.width * image.height > 12_000_000:
                raise ValueError("Invalid car theme background")
            image.verify()
        return data, f'"{member.CRC:08x}-{member.file_size:x}"'


def _theme_backgrounds(response, download):
    data = response.get("data") or {}
    entries = {
        str(item.get("themeId")): item
        for item in (data.get("list") or [])
        if isinstance(item, dict) and item.get("status", "ONLINE") == "ONLINE"
    }
    themes = {}
    for theme_id in THEME_IDS:
        item = entries.get(theme_id, {})
        resource = item.get("resource") or {}
        url, label = resource.get("resourcePkg"), item.get("name")
        if isinstance(url, str) and url and isinstance(label, str) and label:
            checksum = str(resource.get("fileMd5") or "").lower()
            themes["theme-" + theme_id] = ThemeBackground(label, url, checksum, download)
    return themes


@dataclass
class ModelPackage:
    renderer: zipfile.ZipFile
    assets: zipfile.ZipFile
    config: dict
    vehicle_paint_id: int | None = None
    themes: dict = field(default_factory=dict)

    def __post_init__(self):
        html = self.renderer.read("index.html").decode("utf-8-sig")
        head = re.search(r"<head\b[^>]*>", html, re.I)
        if not head:
            raise ValueError("Missing car model renderer head")
        self.html_head, self.html_body = html[:head.end()], html[head.end():]
        self.frame_script = Path(__file__).with_name("static").joinpath(
            "car-model-frame.js").read_text(encoding="utf-8")
        renderer_files = self.renderer.namelist()
        self.has_worker = "FBX.worker.js" in renderer_files
        renderer_js = self.renderer.read("index.js") if "index.js" in renderer_files else b""
        uses_tsp = re.search(rb"\.id_TSP\s*===", renderer_js)
        self.supports_themes = b"SwitchTheme" in renderer_js
        self.backgrounds = ["transparent"]
        if b"setDayOrNightImmediately" in renderer_js:
            self.backgrounds.extend(name for name in ("daytime", "night")
                                    if f"textures/skybox_{name}.jpg" in renderer_files)
        if self.supports_themes:
            self.backgrounds.extend(self.themes)
        else:
            self.themes = {}

        family = _asset_family(self.config)
        families = {family}
        # These two asset families share the renderer's B05 entry point.
        if self.config["carType"] == "B05":
            families.update(f'{alias}_{self.config["year"]}' for alias in ("Lafa5", "Lafa5Ultra"))
        paints = {name: _paint_options(self.assets, name, uses_tsp) for name in families}
        self.variants = {"": Appearance(self.config, self.config["carTypeCode"], paints[family])}
        for filename in sorted(self.assets.namelist()):
            directory, _, name = filename.partition("/")
            prefix = f'{directory}_0_{self.config["rudder"]}_0_'
            if directory not in families or not (name.startswith(prefix) and name.endswith(".csv")):
                continue
            trim = name[len(prefix):-4]
            config = dict(self.config, carTypeCode=trim)
            if not trim or trim == self.config["carTypeCode"] or _asset_family(config) != directory:
                continue
            self.variants[trim] = Appearance(config, trim, paints[directory])

    def choices(self):
        choices = []
        for key, variant in self.variants.items():
            paints = [{"id": color, "label": label} for color, (_, label) in variant.paints.items()]
            choice = {"id": key, "label": variant.label, "paints": paints}
            config = variant.config
            if (config["carType"], config["year"], config["carTypeCode"], config["rudder"]) == (
                "B05", 2026, "515Max", 0
            ):
                # Material labels are normalized before matching the purchase catalog.
                paint_ids = {paint["label"]: paint["id"] for paint in paints}
                choice["factoryPaints"] = [
                    {"label": label, "paint": paint_ids.get(label)} for label in LAFA5_515_MAX_FACTORY_PAINTS
                ]
            choices.append(choice)
        return choices

    def geometry_versions(self):
        return {
            member.filename: [f"{member.CRC:08x}-{member.file_size:x}", member.file_size]
            for member in self.assets.infolist()
            if re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+_(?:starter|full)_car\.fbx",
                            member.filename)
        }

    def _paint_code(self, selection, paint, variant):
        if paint is not None:
            return selection.paints[paint][0]
        code = selection.config["colorCode"]
        # The 3D API can supply a renderer ID even when the vehicle list has a different paint ID.
        if any(code == renderer_id for renderer_id, _ in selection.paints.values()):
            return code
        for paint_id in (self.vehicle_paint_id, code):
            if paint_id in selection.paints:
                return selection.paints[paint_id][0]
        if variant and selection.paints:
            return next(iter(selection.paints.values()))[0]
        return code if code is not None else self.vehicle_paint_id or 0

    def render(self, variant="", paint=None, background="transparent"):
        selection = self.variants.get(variant)
        if (selection is None or (paint is not None and paint not in selection.paints)
            or background not in self.backgrounds):
            return None
        config = dict(selection.config, colorCode=self._paint_code(selection, paint, variant))
        config_json = json.dumps(config).replace("<", "\\u003c")
        theme_path = f"./mate-themes/{background}.png" if background in self.themes else ""
        bootstrap = (f'<script>window.mateCarModelConfig = {config_json};\n'
                     f'window.mateCarModelHasWorker = {json.dumps(self.has_worker)};\n'
                     f'window.mateCarModelBackground = {json.dumps(background)};\n'
                     f'window.mateCarModelTheme = {json.dumps(theme_path)};\n'
                     f'{self.frame_script}</script>')
        return (self.html_head + bootstrap + self.html_body).encode()

    def read_asset(self, name, if_none_match):
        if "\\" in name or any(part in ("", ".", "..") for part in name.split("/")):
            return None
        if name.startswith("mate-themes/"):
            key = name.removeprefix("mate-themes/").removesuffix(".png")
            return self.themes[key].read(if_none_match) if key in self.themes and name.endswith(".png") else None
        for archive in (self.assets, self.renderer):
            try:
                member = archive.getinfo(name)
            except KeyError:
                continue
            # Each ticket serves fixed ZIP contents. Check the entry metadata before decompressing.
            etag = f'"{member.CRC:08x}-{member.file_size:x}"'
            cached = _matches_etag(etag, if_none_match)
            mime = ASSET_MIME.get(Path(name).suffix.lower(), "application/octet-stream")
            return None if cached else archive.read(member), mime, etag
        return None


def _load_package(account, vin):
    from cn_backend import ChinaAPIClient

    client = ChinaAPIClient(username=account)
    car = next((car for car in client.get_vehicle_list() if car.vin.lower() == vin), None)
    if car is None:
        return None
    data = client.get_car_model(car).get("data")
    if not isinstance(data, dict):
        return None
    renderer_key, asset_key = (data.get(key) for key in ("h5Key", "srcKey"))
    if not all(isinstance(key, str) and key.strip() for key in (renderer_key, asset_key)):
        return None
    renderer = _open_package(client.download_car_model_package(car, renderer_key, limit=PACKAGE_LIMIT))
    assets = _open_package(client.download_car_model_package(car, asset_key, limit=PACKAGE_LIMIT))
    paint = re.search(r"color([0-9]{1,2})$", str(car.out_color), re.I)
    package = ModelPackage(renderer, assets, _model_config(data, car), int(paint[1]) if paint else None)
    if package.supports_themes:
        try:
            package.themes = _theme_backgrounds(client.list_car_model_themes(car), client.download_car_theme_package)
            package.backgrounds.extend(package.themes)
        except Exception as error:
            log.warning("CN car theme catalog unavailable (%s)", type(error).__name__)
    return package


@dataclass
class CacheEntry:
    account: str
    vin: str
    expires: float
    ticket: str
    package: ModelPackage | None


class CarModelCache:
    def __init__(self, load=_load_package, clock=time.monotonic):
        self._load = load
        self._clock = clock
        self._entries = ()
        self._generation = 0
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()

    def clear(self):
        with self._lock:
            self._generation += 1
            self._entries = ()

    def open(self, account, vin):
        vin = vin.lower()
        with self._load_lock:
            with self._lock:
                now = self._clock()
                generation = self._generation
                self._entries = tuple(entry for entry in self._entries
                                      if entry.account == account and entry.expires > now)
                for entry in self._entries:
                    if entry.vin == vin:
                        return entry.ticket
            try:
                package = self._load(account, vin)
            except Exception as error:
                # The exception may carry a signed request URL.
                log.warning("CN 3D model unavailable (%s)", type(error).__name__)
                package = None
            ttl = CACHE_SECONDS if package else RETRY_SECONDS
            entry = CacheEntry(account, vin, self._clock() + ttl,
                               secrets.token_urlsafe(24) if package else "", package)
            with self._lock:
                if generation != self._generation:
                    return ""
                self._entries = (entry,) + self._entries[:1]
                return entry.ticket

    def find(self, account, ticket):
        with self._lock:
            return next((entry.package for entry in self._entries
                         if entry.account == account and entry.ticket == ticket
                         and entry.expires > self._clock()), None)


cache = CarModelCache()
