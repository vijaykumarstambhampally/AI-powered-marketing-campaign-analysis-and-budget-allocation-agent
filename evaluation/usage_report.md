# Token Usage and Cost Report

- **Scored Requests in Run:** 500
- **Total Model Calls:** 740
- **Total Input Tokens:** 5,237,682
- **Total Output Tokens (Candidates + Thinking):** 857,063 (candidates: 639,923, thinking: 217,140)
- **Total Cached Input Tokens:** 1,151,596
- **Total Tokens:** 6,094,745
- **Average Tokens per Request:** 12,189.49
- **Estimated Total Cost (USD):** \$3.298280
- **Estimated Cost per Request (USD):** \$0.006597

## Breakdown by Provider and Model

| Provider | Model | Calls | Input Tokens | Output Tokens (incl. Thinking) | Cached Tokens | Total Tokens | Avg Tokens / Request | Estimated Cost (USD) | Avg Cost / Request (USD) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| google | `gemini-3.1-flash-lite` | 486 | 3,203,968 | 506,477 | 405,465 | 3,710,445 | 7,420.89 | \$1.469478 | \$0.002939 |
| google | `gemini-3.5-flash` | 21 | 134,557 | 25,532 | 3,047 | 160,089 | 320.18 | \$0.427510 | \$0.000855 |
| google | `gemini-3.5-flash-lite` | 219 | 1,817,610 | 306,333 | 743,084 | 2,123,943 | 4,247.89 | \$1.110483 | \$0.002221 |
| google | `gemini-3.8-flash` | 14 | 81,547 | 18,721 | 0 | 100,268 | 200.54 | \$0.290809 | \$0.000582 |

## Call Purpose Breakdown

| Purpose | Model Calls |
| --- | ---: |
| `agent_turn` | 732 |
| `debug` | 2 |
| `media_inspect` | 6 |

## Pricing Assumptions (USD per 1M Tokens)

| Model | Input | Output (incl. Thinking) | Cached Input |
| --- | ---: | ---: | ---: |
| `gemini-2.5-flash` | \$0.300 | \$2.500 | \$0.030 |
| `gemini-2.5-flash-lite` | \$0.100 | \$0.400 | \$0.010 |
| `gemini-2.5-pro` | \$1.250 | \$10.000 | \$0.125 |
| `gemini-3.1-flash-lite` | \$0.250 | \$1.500 | \$0.025 |
| `gemini-3.5-flash` | \$1.500 | \$9.000 | \$0.150 |
| `gemini-3.5-flash-lite` | \$0.300 | \$2.500 | \$0.030 |
| `gemini-3.6-flash` | \$1.500 | \$9.000 | \$0.150 |
| `gemini-3.8-flash` | \$1.500 | \$9.000 | \$0.150 |
| `gemini-flash-latest` | \$1.500 | \$9.000 | \$0.150 |
