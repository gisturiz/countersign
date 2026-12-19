# 0011: OpenAI provider settings

**Status:** accepted, 2026-12-17 (M5)

## Context

The comparison needs a model from another lab. The maintainer chose GPT-6.3 Astra (`gpt-6.3-astra`). Both providers must work under the same loop, tools, limits and prompt, or the comparison means nothing.

## Decision

- Use the official SDK and the Responses API, with `medium` effort, as for Claude.
- **Store nothing at OpenAI** (`store: false`). Each request replays the whole conversation, including the model's encrypted reasoning, unchanged.
- Send the same tool schemas as for Claude, in strict mode.
- Treat a refusal or a content-filter stop as a refusal, which escalates to a person.
- Accept the requested model or a dated version of it. Reject any other.
- Retry in our own code, but not when the account is out of credit.

## Consequences

- "Medium" isn't the same amount of thinking for both labs. The comparison is of defaults, not of equal compute.
- The prompt was written while testing Claude, which may favour it.
- OpenAI counts cached tokens inside its input total. We subtract them so that costs are comparable.
