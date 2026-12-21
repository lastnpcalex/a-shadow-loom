"""Existing Admin database selection over live instance/process dependencies."""
import json
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from exo.paths import ROOT


class DatabaseSelectionService:
    def __init__(self, *, instances, child_procs, restart, root=ROOT):
        self.instances = instances
        self.child_procs = child_procs
        self.restart = restart
        self.root = Path(root)

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/api/change-db', self.api_change_db, methods=['POST'])
        return router

    async def api_change_db(self, db_name: str = Body(..., embed=True)):
        cwd = self.root
        db_path = cwd / db_name
        if not db_name.endswith('.db') or not db_path.is_file():
            return JSONResponse({'error': f'Invalid database file: {db_name}'}, status_code=400)

        config_file = cwd / 'config.json'
        config_data = {}
        if config_file.is_file():
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    config_data = json.load(f)
            except Exception:
                pass

        config_data['db_path'] = db_name
        try:
            with open(config_file, 'w', encoding='utf-8') as f:
                json.dump(config_data, f, indent=2)
        except Exception as exc:
            return JSONResponse({'error': f'Failed to write config.json: {exc}'}, status_code=500)

        self.instances()['main']['db'] = db_name
        is_running = False
        proc = self.child_procs().get('main')
        if proc:
            try:
                proc.poll()
                if proc.returncode is None:
                    is_running = True
            except Exception:
                pass
        if is_running:
            await self.restart('main')
        return JSONResponse({'status': 'success', 'db': db_name, 'restarted': is_running})
