"""Hard limits on one ticket."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Limits:
    max_steps: int = 12
    """Model calls."""
    max_tool_calls: int = 30
    """Tool calls across all steps, because one model response can contain many."""
    max_tokens: int = 60_000
    """Uncached input + cache writes + output. Cached reads are excluded here but do cost money."""
    max_seconds: int = 120
    max_output_tokens: int = 8_000
    """Per model call."""
    max_consecutive_malformed: int = 2
    max_consecutive_tool_failures: int = 3


@dataclass(frozen=True, slots=True)
class Usage:
    uncached_input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    @property
    def budgeted(self) -> int:
        return self.uncached_input + self.cache_write + self.output

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            uncached_input=self.uncached_input + other.uncached_input,
            cache_write=self.cache_write + other.cache_write,
            cache_read=self.cache_read + other.cache_read,
            output=self.output + other.output,
        )
