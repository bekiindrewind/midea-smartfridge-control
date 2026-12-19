"""SmartHome account API (setup only): signup, login, appliance bind, token fetch.

Adapted from fiam/home-assistant-midea-connect (smarthome_account.py and
smarthome_binding.py, MIT), which recovered these endpoints from the SmartHome app.
"""
from __future__ import annotations

import hmac
import json
import re
from datetime import datetime
from hashlib import md5, sha256
from secrets import randbelow, token_hex
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

APP_KEY = "ac21b9f9cbfe4ca5a88562ef25e2b768"
BASE_URL = "https://mp-prod.appsmb.com/mas/v5/app/proxy"
REGIONS = "/v1/support/areas/retrive"
COUNTRY_ROUTE = "/v1/unitcenter/router/country"
USER_ROUTE = "/v1/unitcenter/router/user/name"
SEND_CODE = "/v1/user/email/verify/code/get"
VERIFY_CODE = "/v1/user/email/verify/code/auth"
REGISTER = "/mj/user/register"
LOGIN_ID = "/v1/user/login/id/get/new"
LOGIN = "/mj/user/login"
APPLIANCES = "/v1/appliance/user/list/get"
TOKEN = "/v1/iot/secure/getToken"
LOOKUP = "/v1/appliance/sn/apExists"
BIND = "/v1/appliance/user/bind"
AUTH_GET = "/v1/appliance/auth/get"
AUTH_CONFIRM = "/v1/appliance/auth/confirm"
CONFIRM_INFO = "api-product/app/getIotConfirminfo"


class AccountError(Exception):
    def __init__(self, code=None, msg=""):
        super().__init__(f"SmartHome request failed (code={code}) {msg}")
        self.code = code


def _app_material():
    digest = sha256(APP_KEY.encode()).hexdigest()
    return digest[:16].encode(), digest[16:32].encode()


def encrypt_field(value: str) -> str:
    if not value:
        return ""
    key, iv = _app_material()
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(value.encode(), 16)).hex()


def _decrypt(value, key, iv):
    return unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(bytes.fromhex(value)), 16)


class SmartHome:
    def __init__(self, client: httpx.AsyncClient, device_id=None, base_url=BASE_URL):
        self._client = client
        self.base_url = base_url
        self.device_id = device_id or str(uuid4())
        self._access_token = ""
        self._session_key = self._session_iv = None
        self._uid = ""

    def _iot_fields(self):
        return {"format": "2", "appId": "1010", "clientType": 8, "clientSrc": 8,
                "stamp": datetime.now().astimezone().strftime("%Y%m%d%H%M%S"),
                "reqId": str(uuid4()), "language": "en_US", "deviceId": self.device_id}

    async def request(self, path, fields, *, native=False):
        body = {**self._iot_fields(), **fields}
        if native:
            body.pop("clientSrc", None)
            body.update(clientType=1, src="1010", format=2, reqId=uuid4().hex,
                        uid=self._uid, homegroupId="", appVersion="3.19.0",
                        appVNum="3.19.0", clientVersion="3.19.0")
        if path in (REGISTER, LOGIN):
            body = {"timestamp": int(time() * 1000), "data": {
                "appKey": APP_KEY, "deviceId": self.device_id,
                "deviceName": "Laptop", "platform": 10,
                "loginType": 1, "clientData": {}}, "iotData": body}
        encoded = json.dumps(body, ensure_ascii=True, separators=(",", ":"))
        headers = {"Content-Type": "application/json"}
        if native:
            random = token_hex(16)
            headers.update(random=random, secretVersion="1", sign=hmac.new(
                b"PROD_VnoClJI9aikS8dyy", ("meicloud" + encoded + random).encode(),
                sha256).hexdigest())
        elif path != REGISTER:
            random = str(randbelow(90000) + 10000)
            headers.update(random=random, sign=md5(
                ("meicloud" + encoded + random).encode()).hexdigest())
        if self._access_token:
            headers["accessToken"] = self._access_token
        r = await self._client.post(self.base_url, params={"alias": path}, content=encoded,
                                    headers=headers, timeout=20, follow_redirects=False)
        r.raise_for_status()
        result = r.json()
        code = int(result["code"])
        if code not in ((0, 200) if native else (0,)):
            raise AccountError(code, str(result.get("msg", ""))[:200])
        return result.get("data")

    def _set_route(self, data):
        url = urlsplit(data["masUrl"])
        if url.scheme != "https" or not re.fullmatch(r"mp(?:-[a-z]{2,3})?-prod\.appsmb\.com", url.netloc):
            raise AccountError(None, "unexpected route")
        self.base_url = f"https://{url.netloc}{url.path}"

    # ---- signup ----
    async def prepare_registration(self, email, country="US"):
        self.base_url = BASE_URL
        try:
            await self.request(USER_ROUTE, {"userName": encrypt_field(email), "userType": "0",
                                            "platformId": "1"})
        except AccountError as exc:
            if exc.code != 10004:  # 10004 = user does not exist (good)
                raise
        else:
            raise AccountError(3124, "account already exists")
        self._set_route(await self.request(COUNTRY_ROUTE, {"platformId": "1", "countryCode": country}))

    async def send_code(self, email):
        await self.request(SEND_CODE, {"type": "4", "email": encrypt_field(email)})

    async def verify_code(self, email, code):
        data = await self.request(VERIFY_CODE, {"verifyId": code, "newEmail": encrypt_field(email)})
        return data["randomCode"]

    async def register(self, email, password, random_code, country="US"):
        await self.request(REGISTER, {
            "email": encrypt_field(email), "mobile": "",
            "password": encrypt_field(sha256(password.encode()).hexdigest()),
            "randomCode": random_code, "countryCode": country})

    # ---- login ----
    async def login(self, email, password):
        self.base_url = BASE_URL
        self._set_route(await self.request(USER_ROUTE, {
            "userName": encrypt_field(email), "userType": "0", "platformId": "1"}))
        data = await self.request(LOGIN_ID, {"loginAccount": encrypt_field(email), "type": "1"})
        login_id = data["loginId"]
        pw = sha256((login_id + sha256(password.encode()).hexdigest() + APP_KEY).encode()).hexdigest()
        result = await self.request(LOGIN, {"loginAccount": encrypt_field(email),
                                            "password": pw, "type": "1"})
        self._access_token = result["mdata"]["accessToken"]
        if result.get("accessToken") and result.get("randomData"):
            key, iv = _app_material()
            self._session_key = _decrypt(result["accessToken"], key, iv)
            self._session_iv = _decrypt(result["randomData"], key, iv)
        self._uid = str(result.get("uid", ""))

    def enc_s(self, value):
        return AES.new(self._session_key, AES.MODE_CBC, self._session_iv).encrypt(
            pad(value.encode(), 16)).hex()

    def dec_s(self, value):
        return _decrypt(value, self._session_key, self._session_iv).decode()

    # ---- appliances ----
    async def appliances(self):
        data = await self.request(APPLIANCES, {}, native=True)
        out = []
        for item in (data or {}).get("list", []):
            sn = item.get("sn")
            try:
                if isinstance(sn, str) and len(sn) != 32:
                    sn = self.dec_s(sn)
            except Exception:  # noqa: BLE001
                pass
            out.append({"id": str(item.get("id")), "sn": sn, "type": item.get("type"),
                        "name": item.get("name"), "online": item.get("onlineStatus"),
                        "userType": item.get("userType")})
        return out

    async def lookup(self, serial, random_code: bytes):
        data = await self.request(LOOKUP, {"sn": self.enc_s(serial), "randomCode": random_code.hex(),
                                           "forceValidRandomCode": True}, native=True)
        for item in (data or {}).get("list", []):
            decoded = self.dec_s(item["sn"])
            found, _, meta = decoded.partition("#")
            if found.upper() == serial.upper():
                model = str(int(meta[18:20] + meta[16:18], 16)) if len(meta) >= 20 else None
                return {"model_number": model, "meta": meta}
        return None

    async def bind(self, serial, name, appliance_type, time_zone, model_number=None):
        fields = {"referSn": self.enc_s(serial), "applianceName": name,
                  "applianceType": "0x" + appliance_type, "applianceDes": "", "timeZoneID": time_zone}
        if model_number:
            fields["modelNumber"] = model_number
        data = await self.request(BIND, fields, native=True)
        return str(data.get("id", ""))

    async def confirmation_status(self, code):
        data = await self.request(AUTH_GET, {"applianceCode": code}, native=True)
        return data.get("status")

    async def start_confirmation(self, code):
        await self.request(AUTH_CONFIRM, {"applianceCode": code}, native=True)

    async def confirmation_instructions(self, serial, appliance_type):
        try:
            data = await self.request(CONFIRM_INFO, {
                "category": appliance_type, "code": serial[9:17], "version": "", "country": "",
                "sourceSystem": "", "smartProductId": ""}, native=True)
            return re.sub(r"<[^>]*>", " ", str(data.get("confirmDesc", "")))
        except Exception as e:  # noqa: BLE001
            return f"(no instructions: {e})"

    async def get_token(self, udpid, appliance_id):
        data = await self.request(TOKEN, {"udpid": udpid, "applianceCodes": str(appliance_id)})
        for item in data.get("tokenlist", []):
            if str(item.get("udpId", "")).lower() == udpid:
                return item["token"], item["key"]
        raise AccountError(None, "token not in list")
