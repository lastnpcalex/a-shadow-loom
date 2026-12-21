"""Capability-authenticated HTTP facade over the shared media service."""
from fastapi import APIRouter, Body, HTTPException, Request

from exo.core.media_contract import MediaContext, MediaError


def create_media_router(*, service, owner, source_id):
    router = APIRouter()

    async def context(request):
        from search_space.scopes import resolve_scope
        from search_space.index import workspace_key
        scope = resolve_scope(request.headers.get("x-loom-media"))
        if not scope or scope.source_id != source_id() or not scope.run_id:
            raise HTTPException(403, "A live media run capability is required")
        # Resolve liveness and grants from the server, before any job/pin/asset
        # lookup. Ownership fields in a caller's JSON are never accepted.
        run_id, workspace, anchor, child = await owner(scope.conversation_id, scope.run_id)
        if scope.workspace_key != workspace_key(workspace):
            raise HTTPException(403, "Media capability workspace changed")
        return MediaContext(scope.conversation_id, workspace, scope.workspace_key, run_id,
                            anchor_id=anchor if anchor is not None else (child or {}).get("parent_message_id"),
                            child=child, client_id=scope.client_instance_id)

    @router.post("/api/media/{action}")
    async def api_media(action: str, request: Request, arguments: dict = Body(...)):
        ctx = await context(request)
        try:
            return await service.call(ctx, action, arguments)
        except MediaError as exc:
            raise HTTPException(exc.status, exc.public) from None
        except (ValueError, TypeError, KeyError, OSError):
            raise HTTPException(400, {"category": "invalid_request", "message": "Invalid media arguments or unavailable file",
                                      "retryable": False, "duplicate_risk": False}) from None

    router.media_context = context
    return router
