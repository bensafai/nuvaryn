# Model roles

A contract never names a model. It names a **role**, such as `default` or `triage`, and settings map
each role to a chain of model entries. Changing provider, model or fallback order is a settings
change with zero code changes.

```toml
[models.roles.triage]
chain = [
  { provider = "anthropic", model = "<primary model>" },
  { provider = "openai", model = "<fallback model>" },
]
```

The first entry is tried first. If it fails with an error that pydantic-ai's `FallbackModel` treats
as a reason to fall back, the next entry is tried. Each attempted entry gets its own call record,
so the budget and `nvrn runs show` see every request, including the ones that failed.

## Providers

| `provider` | Key setting | Notes |
|---|---|---|
| `openai` | `NUVARYN_PROVIDERS__OPENAI__API_KEY` | Needs the `openai` extra. |
| `anthropic` | `NUVARYN_PROVIDERS__ANTHROPIC__API_KEY` | Needs the `anthropic` extra. |
| `google` | `NUVARYN_PROVIDERS__GOOGLE__API_KEY` | Needs the `google` extra. |
| `openai_compatible` | `NUVARYN_PROVIDERS__OPENAI_COMPATIBLE__API_KEY` | Any OpenAI-compatible server on `base_url`, such as Ollama or vLLM. |

Keys are secrets. Nuvaryn refuses to load them from `nuvaryn.toml`. Put them in the environment, in
`.env` (dev profile only) or in a secret file.

## Offline mode

`models.offline = true` makes the metering layer refuse every request to a real provider. The test
profile forces it on. Tests use pydantic-ai's `TestModel` and `FunctionModel` instead, through the
`fake_model` fixture, so CI never calls a model and never needs a key.

## Embedding roles

`models.embedding_roles` works the same way for embeddings. Only calls through the framework's
embedder are metered. See [Known limits](../limits.md#calls-outside-the-metered-path).
