"""HTTP adapter for curated model pickers; Main injects its catalog and DB."""
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse

from exo.core import model_picker


def create_model_picker_router(*, catalog, database):
    """``catalog`` is an async callable returning the canonical picker groups."""
    router = APIRouter()

    async def view(revision: int, preferences: dict) -> dict:
        groups = await catalog()
        return {
            "revision": revision,
            "preferences": preferences,
            "groups": model_picker.project(groups, preferences),
            # Discovery dropped every curated entry; pickers show provider groups.
            "empty_fallback": model_picker.empty_projection(groups, preferences),
            "catalog": groups,
            **model_picker.editor_view(groups, preferences),
        }

    @router.get("/api/model-picker")
    async def api_model_picker():
        connection = await database.get_db()
        revision, preferences = await model_picker.load(connection)
        result = await view(revision, preferences)
        result["legacy_order"] = await model_picker.needs_order_migration(connection)
        return result

    @router.put("/api/model-picker")
    async def api_save_model_picker(body: dict = Body(...)):
        revision = body.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise HTTPException(400, "revision must be the non-negative integer last loaded")
        try:
            preferences = model_picker.validate(body.get("preferences"))
            if model_picker.empty_projection(await catalog(), preferences):
                raise ValueError("these choices would leave every model picker empty; "
                                 "show at least one available model")
            saved = await model_picker.save(await database.get_db(), revision, preferences)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except model_picker.RevisionConflict as conflict:
            # The losing editor keeps its draft; it receives the winner to
            # compare against instead of an automatic merge.
            return JSONResponse(status_code=409, content={
                "detail": str(conflict),
                **await view(conflict.revision, conflict.preferences),
            })
        _, preferences = await model_picker.load(await database.get_db())
        return await view(saved, preferences)

    return router
