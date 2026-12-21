"""Admin disk, CPU, RAM and GPU diagnostics with checkout-owned resource paths."""
import asyncio
import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from exo.paths import ROOT


class DiagnosticsService:
    def __init__(self, *, run_subprocess, root=ROOT):
        self._run_subprocess = run_subprocess
        self.root = Path(root)

    async def tool_disk_usage(self):
        """Show disk usage for the Loom directory and DB files."""
        cwd = self.root
        lines = []
        for db in sorted(cwd.glob("*.db")):
            size_mb = db.stat().st_size / (1024 * 1024)
            lines.append(f"{db.name}: {size_mb:.1f} MB")
        for wal in sorted(cwd.glob("*.db-wal")):
            size_mb = wal.stat().st_size / (1024 * 1024)
            lines.append(f"{wal.name}: {size_mb:.1f} MB")
        for log in sorted(cwd.glob("*_server.log")):
            size_mb = log.stat().st_size / (1024 * 1024)
            lines.append(f"{log.name}: {size_mb:.1f} MB")
        return JSONResponse({
            "status": "ok",
            "output": "\n".join(lines) or "(no files found)",
        })

    def _run_powershell_cmd_sync(self, cmd: str) -> str:
        """Run a PowerShell command synchronously."""
        try:
            proc = self._run_subprocess(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, text=True, timeout=8,
                cwd=str(self.root)
            )
            return proc.stdout or ""
        except Exception as e:
            return f"Error: {e}"

    async def run_powershell_cmd_async(self, cmd: str) -> str:
        """Run a PowerShell command asynchronously using asyncio.to_thread."""
        return await asyncio.to_thread(self._run_powershell_cmd_sync, cmd)

    async def tool_system_specs(self):
        """System specs diagnostic (CPU-Z / VRAM style)."""
        # 1. CPU Query
        cpu_info = {"Name": "Unknown CPU", "Cores": "?", "Threads": "?", "Speed": "?", "Load": "?"}
        try:
            cmd = "Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed | ConvertTo-Json"
            out = await self.run_powershell_cmd_async(cmd)
            if out.strip():
                data = json.loads(out)
                if isinstance(data, list):
                    data = data[0] if data else {}
                cpu_info["Name"] = data.get("Name", "Unknown CPU").strip()
                cpu_info["Cores"] = data.get("NumberOfCores", "?")
                cpu_info["Threads"] = data.get("NumberOfLogicalProcessors", "?")
                cpu_info["Speed"] = data.get("MaxClockSpeed", "?")
        except Exception as e:
            cpu_info["Error"] = str(e)

        # Get CPU Load
        try:
            cmd = "Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average | Select-Object -ExpandProperty Average"
            out = await self.run_powershell_cmd_async(cmd)
            if out.strip():
                cpu_info["Load"] = int(out.strip())
        except Exception:
            pass

        # 2. RAM Query
        ram_info = {"TotalGB": 0, "FreeGB": 0, "UsedGB": 0, "PercentUsed": 0}
        try:
            cmd = "Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize, FreePhysicalMemory | ConvertTo-Json"
            out = await self.run_powershell_cmd_async(cmd)
            if out.strip():
                data = json.loads(out)
                if isinstance(data, list):
                    data = data[0] if data else {}
                total_kb = data.get("TotalVisibleMemorySize", 0)
                free_kb = data.get("FreePhysicalMemory", 0)
                if total_kb:
                    ram_info["TotalGB"] = total_kb / (1024 * 1024)
                    ram_info["FreeGB"] = free_kb / (1024 * 1024)
                    ram_info["UsedGB"] = ram_info["TotalGB"] - ram_info["FreeGB"]
                    ram_info["PercentUsed"] = (ram_info["UsedGB"] / ram_info["TotalGB"]) * 100
        except Exception as e:
            ram_info["Error"] = str(e)

        # 3. GPU/VRAM Query
        gpu_list = []
        has_nvidia = False

        # Try nvidia-smi first
        try:
            def _run_nvidia_smi():
                return self._run_subprocess(
                    ["nvidia-smi", "--query-gpu=gpu_name,memory.total,memory.used,memory.free,driver_version", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5,
                    cwd=str(self.root)
                )
            proc = await asyncio.to_thread(_run_nvidia_smi)
            if proc.returncode == 0 and proc.stdout.strip():
                has_nvidia = True
                for line in proc.stdout.strip().split("\n"):
                    if not line.strip():
                        continue
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 5:
                        name = parts[0]
                        total_mib = float(parts[1])
                        used_mib = float(parts[2])
                        free_mib = float(parts[3])
                        driver = parts[4]
                        percent_used = (used_mib / total_mib) * 100 if total_mib else 0
                        gpu_list.append({
                            "Source": "nvidia-smi",
                            "Name": name,
                            "TotalGB": total_mib / 1024,
                            "UsedGB": used_mib / 1024,
                            "FreeGB": free_mib / 1024,
                            "PercentUsed": percent_used,
                            "Driver": driver
                        })
        except Exception:
            pass

        # If nvidia-smi failed or returned nothing, try Win32_VideoController fallback
        if not has_nvidia:
            try:
                cmd = "Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM, DriverVersion | ConvertTo-Json"
                out = await self.run_powershell_cmd_async(cmd)
                if out.strip():
                    data = json.loads(out)
                    if not isinstance(data, list):
                        data = [data]
                    for item in data:
                        name = item.get("Name", "Unknown GPU")
                        raw_ram = item.get("AdapterRAM", 0)
                        driver = item.get("DriverVersion", "Unknown")
                        ram_gb = raw_ram / (1024 * 1024 * 1024) if raw_ram and raw_ram > 0 else 0
                        gpu_list.append({
                            "Source": "WMI",
                            "Name": name,
                            "TotalGB": ram_gb,
                            "UsedGB": 0,
                            "FreeGB": 0,
                            "PercentUsed": 0,
                            "Driver": driver
                        })
            except Exception:
                pass

        # Build the HTML output
        html = []

        # ── CPU CARD ──
        cpu_speed_ghz = f"{cpu_info['Speed']}"
        if isinstance(cpu_info['Speed'], (int, float)):
            cpu_speed_ghz = f"{cpu_info['Speed']/1000:.2f} GHz"
        elif isinstance(cpu_info['Speed'], str) and cpu_info['Speed'].isdigit():
            cpu_speed_ghz = f"{int(cpu_info['Speed'])/1000:.2f} GHz"

        cpu_load_section = ""
        if cpu_info['Load'] != "?":
            cpu_load_section = f"""
            <div class="spec-bar-container">
                <div class="spec-bar-label"><span>Current Load</span><span>{cpu_info['Load']}%</span></div>
                <div class="spec-bar-track">
                    <div class="spec-bar-fill fill-cpu" style="width: {cpu_info['Load']}%"></div>
                </div>
            </div>
            """
        html.append(f"""
        <div class="spec-card">
            <div class="spec-header">
                <span class="spec-icon">&#128187;</span>
                <span class="spec-title">CPU Check</span>
            </div>
            <div class="spec-body">
                <div class="spec-row"><span class="spec-lbl">Processor:</span> <span class="spec-val">{cpu_info['Name']}</span></div>
                <div class="spec-row"><span class="spec-lbl">Cores / Threads:</span> <span class="spec-val">{cpu_info['Cores']} Cores / {cpu_info['Threads']} Threads</span></div>
                <div class="spec-row"><span class="spec-lbl">Base/Max Speed:</span> <span class="spec-val">{cpu_speed_ghz}</span></div>
                {cpu_load_section}
            </div>
        </div>
        """)

        # ── RAM CARD ──
        ram_section = ""
        if ram_info["TotalGB"] > 0:
            ram_section = f"""
            <div class="spec-row"><span class="spec-lbl">Total Installed:</span> <span class="spec-val">{ram_info['TotalGB']:.2f} GB</span></div>
            <div class="spec-row"><span class="spec-lbl">Memory In Use:</span> <span class="spec-val">{ram_info['UsedGB']:.2f} GB</span></div>
            <div class="spec-row"><span class="spec-lbl">Memory Free:</span> <span class="spec-val">{ram_info['FreeGB']:.2f} GB</span></div>
            <div class="spec-bar-container">
                <div class="spec-bar-label"><span>Utilization</span><span>{ram_info['PercentUsed']:.1f}%</span></div>
                <div class="spec-bar-track">
                    <div class="spec-bar-fill fill-ram" style="width: {ram_info['PercentUsed']}%"></div>
                </div>
            </div>
            """
        else:
            ram_section = f"<div class='spec-error'>Failed to load RAM details</div>"
        html.append(f"""
        <div class="spec-card">
            <div class="spec-header">
                <span class="spec-icon">&#128190;</span>
                <span class="spec-title">System Memory (RAM)</span>
            </div>
            <div class="spec-body">
                {ram_section}
            </div>
        </div>
        """)

        # ── GPU / VRAM CARDS ──
        for idx, gpu in enumerate(gpu_list):
            gpu_details = ""
            if gpu["Source"] == "nvidia-smi":
                gpu_details = f"""
                <div class="spec-row"><span class="spec-lbl">Model:</span> <span class="spec-val" style="color:#0f6; font-weight:600;">{gpu['Name']}</span></div>
                <div class="spec-row"><span class="spec-lbl">Driver Version:</span> <span class="spec-val">{gpu['Driver']}</span></div>
                <div class="spec-row"><span class="spec-lbl">Total VRAM:</span> <span class="spec-val">{gpu['TotalGB']:.2f} GB</span></div>
                <div class="spec-row"><span class="spec-lbl">Used VRAM:</span> <span class="spec-val">{gpu['UsedGB']:.2f} GB</span></div>
                <div class="spec-row"><span class="spec-lbl">Free VRAM:</span> <span class="spec-val">{gpu['FreeGB']:.2f} GB</span></div>
                <div class="spec-bar-container">
                    <div class="spec-bar-label"><span>VRAM Utilization</span><span>{gpu['PercentUsed']:.1f}%</span></div>
                    <div class="spec-bar-track">
                        <div class="spec-bar-fill fill-gpu" style="width: {gpu['PercentUsed']}%"></div>
                    </div>
                </div>
                """
            else:
                ram_str = f"{gpu['TotalGB']:.2f} GB" if gpu['TotalGB'] > 0 else "N/A or Dynamic"
                gpu_details = f"""
                <div class="spec-row"><span class="spec-lbl">Model:</span> <span class="spec-val">{gpu['Name']}</span></div>
                <div class="spec-row"><span class="spec-lbl">Driver Version:</span> <span class="spec-val">{gpu['Driver']}</span></div>
                <div class="spec-row"><span class="spec-lbl">Reported Video RAM:</span> <span class="spec-val">{ram_str}</span></div>
                <div class="spec-note" style="font-size:10px; color:#666; margin-top:8px;">* Detailed VRAM metrics require an active NVIDIA driver and nvidia-smi tool.</div>
                """

            html.append(f"""
            <div class="spec-card">
                <div class="spec-header">
                    <span class="spec-icon">&#128451;</span>
                    <span class="spec-title">GPU {idx}: {gpu['Name'].split(' ')[0]}</span>
                </div>
                <div class="spec-body">
                    {gpu_details}
                </div>
            </div>
            """)

        wrapped_html = f"""
        <div class="specs-grid">
            {"".join(html)}
        </div>
        """
        return JSONResponse({"status": "ok_html", "output": wrapped_html})

    def router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_route('/tools/disk-usage', self.tool_disk_usage, methods=['POST'])
        router.add_api_route('/tools/system-specs', self.tool_system_specs, methods=['POST'])
        return router
