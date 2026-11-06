# Crawl AI

Crawl AI investigates persisted change events using source evidence. It is optional: public crawling, snapshots, and event detection do not need a provider credential.

## Investigation path

1. The deterministic classifier inspects source categories, file paths, and explicit change metadata. It does not label an ordinary source-file addition as a confirmed feature.
2. The context builder supplies the prior/current artifact references, structured event deltas, changed GitHub file patches, commit metadata, and persisted evidence IDs. Commit messages are labeled as unverified author intent.
3. The selected structured-output adapter returns claims with stable claim IDs, classifications, confidence, verification status, explanation, and evidence IDs.
4. Pydantic validates the schema and evidence links. The investigator checks every referenced ID against persisted evidence, discards provider-authored evidence descriptions in favor of canonical stored evidence, and downgrades a provider's self-asserted `VERIFIED` status to `EVIDENCE_LINKED`.
5. Provider, model, status, structured output, token usage, and provider-reported cost (when returned) are stored in `ai_analyses`. Failures are stored without logging credentials or raw provider response bodies.

Confidence levels are `CONFIRMED`, `HIGH`, `MEDIUM`, `LOW`, and `UNKNOWN`. Classifications support multiple categories. Confirmed/high claims require evidence references. Dependency, build, and artifact metadata alone cannot support a confirmed user-facing new-feature claim.

Evidence linkage is a provenance check, not proof that a semantic conclusion is correct. Reports show confidence and verification status, include investigation limits, and do not call model output independently verified. Generated release reports follow the existing append-only human review workflow; automatic reports enter `PENDING_REVIEW`.

## Providers

Provider-independent HTTP adapters are included for OpenAI, Gemini, Anthropic, OpenAI-compatible chat-completion APIs, and Ollama. Credentials come from `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, or `AI_PROVIDER_API_KEY`; Ollama can run without a key. Provider/model selection, timeout, retry count, and optional base URL are in `config/ai.yml`. No vendor SDK is required.

Automatic release intelligence is pinned to OpenRouter's OpenAI-compatible endpoint and exact model `deepseek/deepseek-v4-flash-0731`; it refuses a different provider or model rather than silently falling back. `AI_PROVIDER_API_KEY` is required to process queued analysis jobs. The model endpoint supports JSON Schema structured output ([model details](https://openrouter.ai/deepseek/deepseek-v4-flash-0731), [structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs)). OpenRouter's usage response is explicitly enabled with `usage: {include: true}` ([OpenRouter support](https://openrouter.ai/support)). The worker honors bounded request timeouts, transient retries, and `Retry-After`. Provider usage costs are stored when present; inspect totals with `nicegram-crawler ai usage`. Rates are route-dependent and can change; check [OpenRouter pricing](https://openrouter.ai/pricing/) before scheduling.

To manually analyze a collected event or inspect scheduler usage:

```bash
nicegram-crawler ai analyze EVENT_ID
nicegram-crawler ai usage
```

The automatic pipeline's provider tests use `httpx.MockTransport`; implementation verification does not send a request to OpenRouter and does not exercise live billing.

## Evidence-grounded search synthesis

`search ask` always retrieves deterministically from persisted releases, events, and evidence. Add `--ai` to ask the configured provider to interpret those records:

```bash
nicegram-crawler search ask "Android 1.64.0" --ai
```

The synthesis context contains at most 25 retrieved records and is bounded to 60,000 characters. Structured claims must cite IDs derived from those retrieved records. The application replaces model-authored evidence descriptions with canonical retrieved records and displays only claims with valid citations; it does not display the provider's uncited free-form summary. Provider errors retain the deterministic answer. The option is explicit because it sends retrieved public evidence to the configured provider and may incur provider usage costs.
