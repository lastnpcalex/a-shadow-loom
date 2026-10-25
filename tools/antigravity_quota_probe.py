"""Zero-turn native AGY quota diagnostic; never print credentials or raw errors."""
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exo.providers.provider_quota_sources import read_antigravity_quota, antigravity_quota_windows, QuotaReadError


async def main():
    try:
        rows = antigravity_quota_windows(await read_antigravity_quota())
    except QuotaReadError as exc:
        print(str(exc))
        return 1
    print(json.dumps({'source': 'Native CLI /usage (zero turns)', 'windows': rows}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
