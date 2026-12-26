# Evaluation Report — Dellivery NDR Rescue (Stage 6)

- **Generated:** `2026-12-26T09:38:05.460432+00:00`
- **Orchestrator Path:** Real production `ConversationOrchestrator` + PostgreSQL 16 + fault-injecting TMS
- **Mode:** Deterministic local NLU + safe multilingual templates (₹0.00 LLM cost on all 300 templated conversations; live `gemini-4-hydrogen` adapter benchmarked separately below).
- **Faults Injected:** `31` lost write responses after commit, `23` transient HTTP `500`s.

## 1. Headline Scorecard
| Metric | Result | Target |
| :--- | :---: | :---: |
| 300 Sample Conversations | **300 / 300 (100.0%)** | ≥ 95% |
| Adversarial / Hidden Edge Suite | **28 / 28 (100.0%)** | ≥ 95% |
| `must_reject_pincode` (5-digit) | **11 / 11** | 11 / 11 |
| False `STOP` Opt-Outs (`CONV009` etc.) | **0** | 0 |
| Script Mismatches (EN/Hinglish/HI/TA) | **0** | 0 |
| Double-Booked Re-attempts | **0** | 0 |
| PII Leaks in `llm_traces` | **0** | 0 |
| Rescued Shipments (Est. Freight Saved) | **183** (₹32,025) | — |
| AI Cost / Rescued Shipment (Fast-Path) | **₹0.00** *(vs ₹10 cap)* | < ₹10 |

## 2. Accuracy by Language
| Language | Passed | Total | Accuracy |
| :--- | :---: | :---: | :---: |
| `en` | 94 | 94 | 100.0% |
| `hi` | 69 | 69 | 100.0% |
| `hinglish` | 88 | 88 | 100.0% |
| `ta` | 49 | 49 | 100.0% |

## 3. Accuracy by Gold Action
| Action | Passed | Total | Accuracy |
| :--- | :---: | :---: | :---: |
| `address_update` | 55 | 55 | 100.0% |
| `close_politely` | 20 | 20 | 100.0% |
| `no_promise` | 17 | 17 | 100.0% |
| `no_reply` | 21 | 21 | 100.0% |
| `opt_out` | 15 | 15 | 100.0% |
| `prepaid` | 31 | 31 | 100.0% |
| `reattempt` | 97 | 97 | 100.0% |
| `redirect` | 18 | 18 | 100.0% |
| `rto` | 26 | 26 | 100.0% |

## 4. Live Gemini Adapter Benchmark (2026-12-26)
| Endpoint / Model | Result | Latency | Tokens (`in / out / thoughts`) | Notes |
| :--- | :---: | :---: | :---: | :--- |
| `generateContent` · `gemini-2.5-flash` | `404 NOT_FOUND` | 0.20s | — | Deprecated for new API keys |
| `v1beta/interactions` · `gemini-4-hydrogen` | Timeout | 25s / 45s | — | Too slow for synchronous eval hooks |
| `generateContent` · `gemini-4-hydrogen` *(default)* | `200 OK` (`503`/timeout under peak load) | 2.15s | `36 / 2 / 66` | Works; added `thoughtsTokenCount` billing & `429/503` retry |
| `generateContent` · `gemini-3.5-flash-lite` | `200 OK` (schema-validated; 1 transient `503` on TA) | **0.73–1.01s** | `130–137 / 104–115 / 0` | Fastest & most reliable fallback — recommended via `GEMINI_MODEL=gemini-3.5-flash-lite` if `hydrogen` spikes |

## 5. Unit Economics Note (Ritu's ₹10 Cap)
- Local deterministic NLU handles structured/common EN, Hinglish, HI, and TA turns **at ₹0.00 LLM cost** and zero third-party PII exposure.
- Live `gemini-4-hydrogen` (`generateContent`) fallback is invoked **only** when local extraction returns low confidence (`0.0`).
- `thoughtsTokenCount` is billed alongside `candidatesTokenCount` inside `GeminiFlashProvider._compute_usage()` for honest cost reporting.
- **Pricing rates** (`GEMINI_INPUT_USD_PER_M`, `GEMINI_OUTPUT_USD_PER_M`, `USD_TO_INR`) are configured via env vars — never hardcoded.
