"""Bounded Claude quota diagnostic. Never print credentials or response bodies."""
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from exo.providers import provider_quota_sources as sources


async def main():
    try:
        result = await sources.read_claude_quota()
        print(json.dumps({'quota_status': 'ok', 'observed_at': result.get('_observed_at'),
                          'windows': sources.claude_quota_windows(result)}))
        return 0
    except sources.QuotaReadError as exc:
        print(json.dumps({'quota_status': 'failed', 'diagnostic': str(exc)}))
    except Exception as exc:
        print(json.dumps({'quota_status': 'failed', 'error_type': type(exc).__name__}))
    return 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
