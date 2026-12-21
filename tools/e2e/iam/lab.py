"""本机临时身份源。只连接 run.sh 的回环端口，使用部署模板和真正的签名与登录流程。"""

import asyncio
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import yaml
from harness import database, mount_spa
from portal_fakes import FakeLiteLLM
from pydantic import SecretStr

from portal_api.main import create_app
from portal_api.settings import Settings

LAB = Path(os.environ["IAM_LAB"])
PORTAL = "http://127.0.0.1:38132"
MAIN = "https://127.0.0.1:38143"
BACKUP = "https://127.0.0.1:38144"


def federate(http: httpx.Client) -> str:
    base = "/admin/realms/staff"
    parent = http.get(base).raise_for_status().json()["id"]
    options = {
        "enabled": "true",
        "priority": "0",
        "vendor": "other",
        "importEnabled": "true",
        "editMode": "READ_ONLY",
        "syncRegistrations": "false",
        "connectionUrl": "ldap://127.0.0.1:38139",
        "usersDn": "ou=staff,dc=lab,dc=invalid",
        "bindDn": "cn=reader,dc=lab,dc=invalid",
        "bindCredential": (LAB / "bind").read_text().strip(),
        "authType": "simple",
        "userObjectClasses": "inetOrgPerson",
        "usernameLDAPAttribute": "uid",
        "rdnLDAPAttribute": "uid",
        "uuidLDAPAttribute": "entryUUID",
        "searchScope": "1",
        "pagination": "true",
        "useTruststoreSpi": "never",
        "validatePasswordPolicy": "false",
    }
    provider = (
        http.post(
            base + "/components",
            json={
                "parentId": parent,
                "name": "iam-ldap",
                "providerId": "ldap",
                "providerType": "org.keycloak.storage.UserStorageProvider",
                "config": {k: [v] for k, v in options.items()},
            },
        )
        .raise_for_status()
        .headers["Location"]
        .rsplit("/", 1)[1]
    )
    [frank] = (
        http.get(base + "/users", params={"username": "frank", "exact": "true"})
        .raise_for_status()
        .json()
    )
    assert frank["federationLink"] == provider
    return str(frank["id"])


def provision(url: str, realm: dict[str, Any], people: dict[str, Any], secret: str) -> None:
    name = realm["realm"]
    with httpx.Client(base_url=url, timeout=30) as http:
        for _ in range(120):
            try:
                if http.get("/realms/master").is_success:
                    break
            except httpx.TransportError:
                pass
            time.sleep(1)
        login = http.post(
            "/realms/master/protocol/openid-connect/token",
            data={
                "client_id": "admin-cli",
                "username": "lab",
                "password": (LAB / "password").read_text().strip(),
                "grant_type": "password",
            },
        ).raise_for_status()
        http.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        client = realm["clients"][0]
        client.update(redirectUris=[PORTAL + "/*"], webOrigins=[PORTAL])
        if name == "staff":
            realm["clients"][1]["secret"] = secret
        for username, user in people.items():
            credentials = [{"type": "password", "value": user["password"], "temporary": False}]
            if name == "staff":
                credentials.append(
                    {
                        "type": "otp",
                        "userLabel": "演练",
                        "secretData": json.dumps({"value": user["otp"]}),
                        "credentialData": json.dumps(
                            {
                                "subType": "totp",
                                "digits": 6,
                                "counter": 0,
                                "period": 30,
                                "algorithm": "HmacSHA1",
                            }
                        ),
                    }
                )
            realm.setdefault("users", []).append(
                {
                    "id": user["id"],
                    "username": username,
                    "enabled": True,
                    "email": username + "@example.invalid",
                    "emailVerified": True,
                    "firstName": "Lab",
                    "lastName": username,
                    "credentials": credentials,
                    "realmRoles": ["platform_admin"] if name == "staff" else [],
                }
            )
        http.post("/admin/realms", json=realm).raise_for_status()
        if name == "staff" and url == MAIN:
            (LAB / "frank").write_text(federate(http))
        for user in people.values():
            row = http.get(f"/admin/realms/{name}/users/{user['id']}").raise_for_status().json()
            assert row["id"] == user["id"]
        print("已导入", url, name, flush=True)


def setup() -> dict[str, Any]:
    def users(*names: str) -> dict[str, Any]:
        return {
            n: {
                "password": secrets.token_urlsafe(20),
                "otp": secrets.token_hex(12),
                "id": str(uuid.uuid4()),
            }
            for n in names
        }

    def templates() -> list[dict[str, Any]]:
        return [
            d["spec"]["realm"]
            for d in yaml.safe_load_all((LAB / "realm.yaml").read_text())
            if d["kind"] == "KeycloakRealmImport"
        ]

    primary, customer = templates()
    staff = users("alice", "bob", "dan")
    retail = users("alice")
    fallback = users("alice", "bob")
    secret = secrets.token_hex(24)
    provision(MAIN, primary, staff, secret)
    provision(MAIN, customer, retail, secret)
    provision(BACKUP, templates()[0], fallback, secrets.token_hex(24))
    return {"staff": staff, "customer": retail, "recovery": fallback, "secret": secret}


async def serve(profiles: dict[str, Any]) -> None:
    staff = MAIN + "/realms/staff"
    customer = MAIN + "/realms/customer"
    recovery = BACKUP + "/realms/staff"
    jwks = "/protocol/openid-connect/certs"
    async with database(
        os.getenv("IAM_TEST_ADMIN_URL", "postgresql://postgres@127.0.0.1:38141/postgres")
    ) as url:
        settings = Settings(
            database_url=url,
            oidc_issuer=staff,
            oidc_jwks_url=staff + jwks,
            oidc_customer_issuer=customer,
            oidc_customer_jwks_url=customer + jwks,
            recovery_issuer=recovery,
            recovery_jwks_url=recovery + jwks,
            recovery_accounts={
                u["id"]: profiles["staff"][name]["id"] for name, u in profiles["recovery"].items()
            },
            oidc_require_staff_mfa=True,
            idp_admin_url=MAIN,
            idp_sync_client_secret=SecretStr(profiles["secret"]),
            scim_url="https://127.0.0.1:38135",
            scim_ca_file=str(LAB / "k.crt"),
            scim_token=SecretStr((LAB / "scim-token").read_text()),
        )
        if os.getenv("LITELLM_CONTRACT_KEY"):
            settings.litellm_base_url = os.environ["LITELLM_CONTRACT_URL"]
            settings.litellm_master_key = SecretStr(os.environ["LITELLM_CONTRACT_KEY"])
            app = create_app(settings)
        else:
            app = create_app(settings, litellm=FakeLiteLLM().admin())
        mount_spa(app, Path(os.getenv("IAM_DIST", "apps/portal_web/dist")))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=38132, access_log=False))
        await server.serve()


if __name__ == "__main__":
    target = LAB / "profiles"
    if not target.exists():
        target.write_text(json.dumps(setup()))
    asyncio.run(serve(json.loads(target.read_text())))
