"""One Redis budget for scheduled, manual and backfill Gemini calls."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
PREFIX = "gemini:{sector-momentum}:"
# Reserve before sending. Failed attempts also consume budget. The day key
# changes at Pacific midnight even on daylight-saving transition days.
RESERVE = """
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[1]) then return -1 end
local wait = redis.call('PTTL', KEYS[2])
if wait > 0 then return wait end
redis.call('SET', KEYS[2], '1', 'PX', ARGV[2])
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 172800)
return 0
"""


class RateLimiter:
    def __init__(self, rpm: int = 5, rpd: int = 20):
        # Guard legacy environment overrides against the project's free-tier caps.
        self.rpm = min(rpm, 5)
        self.rpd = min(rpd, 20)

    @staticmethod
    def day_key() -> str:
        return PREFIX + datetime.now(PACIFIC).date().isoformat()

    async def acquire(self, redis) -> bool:
        if self.rpm <= 0 or self.rpd <= 0:
            return False
        while True:
            delay = await redis.eval(
                RESERVE, 2, self.day_key(), PREFIX + "next", self.rpd, 60000 // self.rpm + 250
            )
            if delay <= 0:
                return delay == 0
            await asyncio.sleep(delay / 1000)

    async def pause_today(self, redis) -> None:
        """Stop all app jobs after a provider quota error, including external usage."""
        await redis.set(self.day_key(), self.rpd, ex=172800)
