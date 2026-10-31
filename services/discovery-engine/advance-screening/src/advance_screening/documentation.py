"""Self-hosted Swagger UI with same-realm operator SSO bootstrap."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, Response

ASSETS = Path(__file__).resolve().parents[2] / "swagger-assets"


def _security_headers(issuer: str) -> dict[str, str]:
    parsed = urlsplit(issuer)
    identity_origin = parsed.scheme + "://" + parsed.netloc
    return {
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self' "
            + identity_origin
            + "; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }


def _bootstrap_script(issuer: str, client_id: str) -> str:
    authorization_url = issuer.rstrip("/") + "/protocol/openid-connect/auth"
    token_url = issuer.rstrip("/") + "/protocol/openid-connect/token"
    configuration = json.dumps(
        {
            "authorizationUrl": authorization_url,
            "tokenUrl": token_url,
            "clientId": client_id,
        },
        separators=(",", ":"),
    )
    return rf"""
"use strict";
const configuration = {configuration};
const cookieName = "aelev_asc_swagger_pkce";
const callbackUrl = window.location.origin + window.location.pathname;
const openapiUrl = window.location.pathname.replace(/\/docs$/, "/openapi.json");

function base64url(bytes) {{
  let binary = "";
  for (const value of bytes) binary += String.fromCharCode(value);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}}

function randomValue(length) {{
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  return base64url(bytes);
}}

function transientCookie(value, maxAge) {{
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = cookieName + "=" + encodeURIComponent(value)
    + "; Path=" + window.location.pathname + "; SameSite=Lax; Max-Age=" + maxAge
    + secure;
}}

function readTransientCookie() {{
  const prefix = cookieName + "=";
  const item = document.cookie.split("; ").find(value => value.startsWith(prefix));
  return item ? decodeURIComponent(item.slice(prefix.length)) : null;
}}

async function beginAuthorization() {{
  const verifier = randomValue(64);
  const state = randomValue(32);
  const encodedVerifier = new TextEncoder().encode(verifier);
  const digest = await crypto.subtle.digest("SHA-256", encodedVerifier);
  transientCookie(JSON.stringify({{ verifier, state }}), 600);
  const parameters = new URLSearchParams({{
    response_type: "code",
    response_mode: "fragment",
    client_id: configuration.clientId,
    redirect_uri: callbackUrl,
    scope: "openid profile",
    state,
    code_challenge: base64url(new Uint8Array(digest)),
    code_challenge_method: "S256",
  }});
  window.location.replace(configuration.authorizationUrl + "?" + parameters);
}}

function showError(error) {{
  const root = document.getElementById("swagger-ui");
  root.textContent = "Не удалось авторизовать Swagger: " + String(error);
  root.className = "swagger-auth-error";
}}

function renderSwagger(accessToken) {{
  let reauthorizationStarted = false;
  window.ui = SwaggerUIBundle({{
    url: openapiUrl,
    dom_id: "#swagger-ui",
    deepLinking: true,
    validatorUrl: null,
    persistAuthorization: false,
    requestInterceptor: request => {{
      request.headers = request.headers || {{}};
      request.headers.Authorization = "Bearer " + accessToken;
      return request;
    }},
    responseInterceptor: response => {{
      if (response.status === 401 && !reauthorizationStarted) {{
        reauthorizationStarted = true;
        void beginAuthorization().catch(showError);
      }}
      return response;
    }},
  }});
}}

async function start() {{
  const query = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const providerError = query.get("error");
  if (providerError) throw new Error(providerError);
  const code = query.get("code");
  if (!code) {{
    await beginAuthorization();
    return;
  }}
  const transient = readTransientCookie();
  transientCookie("", 0);
  if (!transient) throw new Error("утрачено временное состояние PKCE");
  const saved = JSON.parse(transient);
  if (query.get("state") !== saved.state) throw new Error("OIDC state не совпадает");
  const response = await fetch(configuration.tokenUrl, {{
    method: "POST",
    credentials: "omit",
    headers: {{ "Content-Type": "application/x-www-form-urlencoded" }},
    body: new URLSearchParams({{
      grant_type: "authorization_code",
      client_id: configuration.clientId,
      redirect_uri: callbackUrl,
      code,
      code_verifier: saved.verifier,
    }}),
  }});
  if (!response.ok) throw new Error("обмен кода завершился HTTP " + response.status);
  const token = await response.json();
  if (typeof token.access_token !== "string") {{
    throw new Error("access token отсутствует");
  }}
  history.replaceState(null, "", window.location.pathname);
  renderSwagger(token.access_token);
}}

void start().catch(showError);
""".strip()


def install_documentation(app: FastAPI, *, issuer: str, client_id: str) -> None:
    """Install self-hosted docs that obtain an own token through shared SSO."""
    headers = _security_headers(issuer)

    @app.get("/docs", include_in_schema=False)
    def documentation() -> HTMLResponse:
        return HTMLResponse(
            '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>DRP Advance Screening — Swagger</title>"
            '<link rel="stylesheet" href="./docs/assets/swagger-ui.css"></head>'
            '<body><div id="swagger-ui"></div>'
            '<script src="./docs/assets/swagger-ui-bundle.js"></script>'
            '<script src="./docs/init.js"></script></body></html>',
            headers=headers,
        )

    @app.get("/docs/init.js", include_in_schema=False)
    def initialize_documentation() -> Response:
        return Response(
            _bootstrap_script(issuer, client_id),
            media_type="application/javascript",
            headers=headers,
        )

    @app.get("/docs/assets/swagger-ui-bundle.js", include_in_schema=False)
    def javascript() -> FileResponse:
        return FileResponse(
            ASSETS / "swagger-ui-bundle.js",
            media_type="text/javascript",
            headers=headers,
        )

    @app.get("/docs/assets/swagger-ui.css", include_in_schema=False)
    def stylesheet() -> FileResponse:
        return FileResponse(
            ASSETS / "swagger-ui.css", media_type="text/css", headers=headers
        )
