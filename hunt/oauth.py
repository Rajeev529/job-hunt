"""OAuth 2.1 authorization-server provider for the MCP endpoint.
Claude registers itself (DCR), sends the person to /oauth/continue/<id>/ where they log in
(or sign up) with THEIR OWN JobHunt account, and gets a token bound to that user."""
import secrets
import time

from asgiref.sync import sync_to_async
from django.conf import settings
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams,
                                      RefreshToken)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .models import AuthToken, OAuthClient, OAuthCode, PendingAuth

SCOPES = ["jobs"]
ACCESS_TTL = 60 * 60 * 24          # 24h
REFRESH_TTL = 60 * 60 * 24 * 90    # 90d


def _new(kind, client_id, user_id, ttl):
    return AuthToken.objects.create(
        token=secrets.token_urlsafe(40), kind=kind, client_id=client_id, user_id=user_id,
        expires_at=(time.time() + ttl) if ttl else None)


def _issue(client_id, user_id):
    a = _new("access", client_id, user_id, ACCESS_TTL)
    r = _new("refresh", client_id, user_id, REFRESH_TTL)
    return OAuthToken(access_token=a.token, token_type="Bearer", expires_in=ACCESS_TTL,
                      refresh_token=r.token, scope=" ".join(SCOPES))


class JobHuntProvider:
    async def get_client(self, client_id):
        row = await sync_to_async(OAuthClient.objects.filter(client_id=client_id).first)()
        return OAuthClientInformationFull.model_validate(row.info) if row else None

    async def register_client(self, client_info):
        await sync_to_async(OAuthClient.objects.update_or_create)(
            client_id=client_info.client_id,
            defaults={"info": client_info.model_dump(mode="json")})

    async def authorize(self, client, params: AuthorizationParams):
        pid = secrets.token_urlsafe(24)
        await sync_to_async(PendingAuth.objects.create)(
            id=pid, client_id=client.client_id, params=params.model_dump(mode="json"))
        return f"{settings.BASE_URL}/oauth/continue/{pid}/"

    async def load_authorization_code(self, client, authorization_code):
        def _l():
            row = OAuthCode.objects.filter(code=authorization_code, client_id=client.client_id).first()
            if not row or row.expires_at < time.time():
                return None
            p = row.params
            return AuthorizationCode(
                code=row.code, scopes=SCOPES, expires_at=row.expires_at, client_id=row.client_id,
                code_challenge=p["code_challenge"], redirect_uri=p["redirect_uri"],
                redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"],
                resource=p.get("resource"), subject=str(row.user_id))
        return await sync_to_async(_l)()

    async def exchange_authorization_code(self, client, authorization_code):
        def _x():
            OAuthCode.objects.filter(code=authorization_code.code).delete()
            return _issue(client.client_id, int(authorization_code.subject))
        return await sync_to_async(_x)()

    async def load_refresh_token(self, client, refresh_token):
        def _l():
            row = AuthToken.objects.filter(token=refresh_token, kind="refresh",
                                           client_id=client.client_id).first()
            if not row or (row.expires_at and row.expires_at < time.time()):
                return None
            return RefreshToken(token=row.token, client_id=row.client_id, scopes=SCOPES,
                                expires_at=int(row.expires_at) if row.expires_at else None,
                                subject=str(row.user_id))
        return await sync_to_async(_l)()

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        def _x():
            AuthToken.objects.filter(token=refresh_token.token).delete()
            return _issue(client.client_id, int(refresh_token.subject))
        return await sync_to_async(_x)()

    async def load_access_token(self, token):
        def _l():
            row = AuthToken.objects.filter(token=token, kind__in=["access", "pat"]).first()
            if not row or (row.expires_at and row.expires_at < time.time()):
                return None
            return AccessToken(token=row.token, client_id=row.client_id, scopes=SCOPES,
                               expires_at=int(row.expires_at) if row.expires_at else None,
                               subject=str(row.user_id))
        return await sync_to_async(_l)()

    async def revoke_token(self, token):
        await sync_to_async(AuthToken.objects.filter(token=token.token).delete)()
