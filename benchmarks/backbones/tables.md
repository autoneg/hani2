### Assistant role (default prompt)

| Backbone             | Trials | Valid | Deal | Goal met | Human utility | Gain vs no Assistant [95% CI] | Suggestions taken / neg. | LLM calls / neg. | Median latency (s) | Empty replies | Errors | Tokens in / out per neg. |
| -------------------- | -----: | ----: | ---: | -------: | ------------: | ----------------------------: | -----------------------: | ---------------: | -----------------: | ------------: | -----: | -----------------------: |
| deepseek-v4-pro:0813 |     18 |  100% |  56% |      56% |          0.41 |       +0.041 [-0.028, +0.153] |                     0.44 |             13.4 |               5.10 |            2% |     0% |              188k / 8.2k |
| deepseek-v4.1-flash  |     18 |   89% |  61% |      69% |          0.43 |       +0.057 [-0.044, +0.171] |                     2.50 |             27.0 |               4.31 |            9% |     0% |             486k / 21.2k |
| gemma4:31b           |     18 |  100% |  61% |      61% |          0.43 |       +0.062 [-0.024, +0.189] |                     1.06 |             16.9 |               0.94 |            1% |     0% |              254k / 2.1k |
| glm-5.3              |     18 |   83% |  50% |      60% |          0.31 |       -0.056 [-0.176, +0.033] |                     0.56 |             14.6 |               7.25 |           37% |     0% |             220k / 16.8k |
| glm-5.3-flash        |     18 |   83% |  67% |      80% |          0.41 |       +0.039 [-0.106, +0.171] |                     1.06 |             17.8 |               6.27 |           31% |     0% |             253k / 19.5k |
| gpt-oss:120b         |     18 |  100% |  72% |      72% |          0.47 |       +0.103 [+0.011, +0.231] |                     0.67 |             16.7 |               1.23 |            0% |     0% |              211k / 5.4k |
| kimi-k2.6            |     18 |  100% |  72% |      72% |          0.43 |       +0.061 [-0.011, +0.155] |                     0.94 |             17.9 |               4.86 |            5% |     0% |             248k / 11.2k |
| kimi-k3              |     18 |   94% |  61% |      59% |          0.40 |       +0.033 [-0.081, +0.176] |                     0.50 |             17.3 |               3.09 |            0% |     0% |              262k / 5.7k |
| mimo-v2.6-pro        |     18 |  100% |  72% |      67% |          0.40 |       +0.030 [-0.031, +0.110] |                     0.22 |             15.7 |               4.68 |           24% |     0% |             248k / 16.5k |
| minimax-m3           |     18 |   83% |  50% |      53% |          0.35 |       -0.019 [-0.083, +0.046] |                     0.00 |             14.3 |              19.42 |           57% |     0% |             209k / 21.6k |
| mistral-large-4      |     18 |   72% |  50% |      69% |          0.36 |       -0.013 [-0.064, +0.036] |                     0.28 |             13.1 |              11.02 |            4% |    34% |              111k / 4.6k |
| nemotron-3-super     |     18 |  100% |  61% |      61% |          0.41 |       +0.041 [-0.036, +0.154] |                     0.56 |             13.3 |               3.12 |            0% |     0% |              196k / 7.7k |

_Default prompt, all backbones pooled (216 trials): gain vs no Assistant +0.032 [+0.003, +0.060]._

_No-Assistant control: 18 trials, deal 50%, human utility 0.37._

### Assistant role (optimised prompt)

| Backbone             | Trials | Valid | Deal | Goal met | Human utility | Gain vs no Assistant [95% CI] | Suggestions taken / neg. | LLM calls / neg. | Median latency (s) | Empty replies | Errors | Tokens in / out per neg. |
| -------------------- | -----: | ----: | ---: | -------: | ------------: | ----------------------------: | -----------------------: | ---------------: | -----------------: | ------------: | -----: | -----------------------: |
| deepseek-v4-pro:0813 |     18 |  100% |  50% |      50% |          0.36 |       -0.006 [-0.042, +0.025] |                     0.61 |             13.9 |               4.87 |            5% |     0% |              113k / 9.5k |
| deepseek-v4.1-flash  |     18 |   89% |  44% |      50% |          0.31 |       -0.063 [-0.184, +0.019] |                     1.50 |             23.3 |               4.01 |           12% |     0% |             269k / 21.3k |
| gemma4:31b           |     18 |   94% |  67% |      71% |          0.42 |       +0.049 [-0.011, +0.154] |                     0.50 |             17.1 |               0.98 |            5% |     0% |              124k / 2.5k |
| glm-5.3              |     18 |  100% |  61% |      61% |          0.38 |       +0.008 [-0.028, +0.053] |                     0.33 |             16.2 |               8.80 |           47% |     0% |             127k / 21.6k |
| glm-5.3-flash        |     18 |   83% |  33% |      40% |          0.29 |       -0.077 [-0.190, +0.000] |                     0.94 |             16.6 |               8.15 |           44% |     0% |             126k / 21.2k |
| gpt-oss:120b         |     18 |   89% |  61% |      69% |          0.40 |       +0.032 [-0.031, +0.109] |                     0.50 |             18.4 |               1.47 |            0% |     0% |              115k / 6.5k |
| kimi-k2.6            |     18 |   94% |  61% |      65% |          0.41 |       +0.044 [-0.028, +0.159] |                     0.28 |             14.7 |               4.97 |           11% |     0% |              82k / 11.6k |
| kimi-k3              |     18 |   94% |  50% |      53% |          0.39 |       +0.018 [-0.056, +0.110] |                     0.61 |             14.7 |               6.07 |           15% |     0% |             108k / 11.5k |
| mimo-v2.6-pro        |     18 |  100% |  56% |      56% |          0.37 |       -0.003 [-0.036, +0.022] |                     0.28 |             14.9 |               5.61 |           27% |     0% |             135k / 16.8k |
| minimax-m3           |     18 |   94% |  67% |      71% |          0.41 |       +0.037 [-0.008, +0.096] |                     0.22 |             18.7 |              20.66 |           53% |     1% |             193k / 27.0k |
| mistral-large-4      |     18 |   83% |  44% |      53% |          0.35 |       -0.023 [-0.082, +0.028] |                     0.28 |             16.7 |              10.69 |            5% |    33% |               99k / 6.7k |
| nemotron-3-super     |     18 |   83% |  50% |      60% |          0.33 |       -0.035 [-0.162, +0.057] |                     0.44 |             16.5 |               2.96 |            1% |     0% |              139k / 7.7k |

_Optimised prompt, all backbones pooled (216 trials): gain vs no Assistant -0.002 [-0.023, +0.021]._

### Optimised prompt vs default prompt (Assistant role)

_Optimised: compact state JSON, only the newest state snapshot, short tool descriptions. Paired by trial (scenario, persona, opponent, seed)._

| Backbone             | Valid (default → opt.) | Human utility (default → opt.) |  Paired change [95% CI] | Tokens in per neg. (default → opt.) | Input change | Median latency (default → opt.) |
| -------------------- | ---------------------: | -----------------------------: | ----------------------: | ----------------------------------: | -----------: | ------------------------------: |
| deepseek-v4-pro:0813 |            100% → 100% |                    0.41 → 0.36 | -0.046 [-0.155, +0.020] |                         188k → 113k |         -40% |                     5.10 → 4.87 |
| deepseek-v4.1-flash  |              89% → 89% |                    0.43 → 0.31 | -0.120 [-0.266, +0.004] |                         486k → 269k |         -45% |                     4.31 → 4.01 |
| gemma4:31b           |             100% → 94% |                    0.43 → 0.42 | -0.013 [-0.140, +0.080] |                         254k → 124k |         -51% |                     0.94 → 0.98 |
| glm-5.3              |             83% → 100% |                    0.31 → 0.38 | +0.065 [-0.006, +0.178] |                         220k → 127k |         -42% |                     7.25 → 8.80 |
| glm-5.3-flash        |              83% → 83% |                    0.41 → 0.29 | -0.116 [-0.282, +0.059] |                         253k → 126k |         -50% |                     6.27 → 8.15 |
| gpt-oss:120b         |             100% → 89% |                    0.47 → 0.40 | -0.072 [-0.140, -0.018] |                         211k → 115k |         -46% |                     1.23 → 1.47 |
| kimi-k2.6            |             100% → 94% |                    0.43 → 0.41 | -0.018 [-0.081, +0.044] |                          248k → 82k |         -67% |                     4.86 → 4.97 |
| kimi-k3              |              94% → 94% |                    0.40 → 0.39 | -0.016 [-0.103, +0.065] |                         262k → 108k |         -59% |                     3.09 → 6.07 |
| mimo-v2.6-pro        |            100% → 100% |                    0.40 → 0.37 | -0.033 [-0.113, +0.029] |                         248k → 135k |         -46% |                     4.68 → 5.61 |
| minimax-m3           |              83% → 94% |                    0.35 → 0.41 | +0.056 [-0.023, +0.132] |                         209k → 193k |          -7% |                   19.42 → 20.66 |
| mistral-large-4      |              72% → 83% |                    0.36 → 0.35 | -0.010 [-0.068, +0.046] |                          111k → 99k |         -11% |                   11.02 → 10.69 |
| nemotron-3-super     |             100% → 83% |                    0.41 → 0.33 | -0.076 [-0.230, +0.051] |                         196k → 139k |         -29% |                     3.12 → 2.96 |

_Across all backbones (216 paired trials): input tokens per negotiation -44%, human utility -0.033 [-0.064, -0.004]._

### Opponent role

| Backbone             | Trials | Valid | Deal | Opponent utility | Human utility | Welfare | LLM calls / neg. | Median latency (s) | p90 latency (s) | Empty replies | Errors | Tokens in / out per neg. |
| -------------------- | -----: | ----: | ---: | ---------------: | ------------: | ------: | ---------------: | -----------------: | --------------: | ------------: | -----: | -----------------------: |
| deepseek-v4-pro:0813 |     18 |   94% |  83% |             0.34 |          0.75 |    1.09 |             20.0 |               2.65 |           31.78 |            0% |     0% |              62k / 12.7k |
| deepseek-v4.1-flash  |     18 |  100% |  94% |             0.37 |          0.69 |    1.07 |             12.8 |               1.79 |            5.23 |            0% |     0% |               45k / 6.2k |
| gemma4:31b           |     18 |  100% |  89% |             0.33 |          0.72 |    1.05 |             11.8 |               0.78 |            2.33 |            0% |     0% |               40k / 1.4k |
| glm-5.3              |     18 |   94% |  89% |             0.41 |          0.74 |    1.15 |             12.4 |               3.85 |           73.88 |            0% |     0% |              40k / 14.1k |
| glm-5.3-flash        |     18 |   94% |  94% |             0.41 |          0.75 |    1.16 |             14.3 |               5.27 |           37.24 |            0% |     0% |              46k / 11.4k |
| gpt-oss:120b         |     18 |  100% |  83% |             0.32 |          0.68 |    1.01 |              8.8 |               2.29 |            5.08 |            0% |     0% |               24k / 4.8k |
| kimi-k2.6            |     18 |  100% |  89% |             0.38 |          0.71 |    1.10 |             10.8 |               7.41 |           42.94 |            0% |     0% |              31k / 16.3k |
| kimi-k3              |     18 |  100% |  89% |             0.42 |          0.66 |    1.08 |             11.6 |               2.35 |           13.72 |            0% |     0% |               41k / 4.4k |
| mimo-v2.6-flash      |     18 |  100% |  78% |             0.37 |          0.58 |    0.95 |             10.7 |               1.20 |            3.48 |            0% |     0% |               36k / 2.2k |
| mimo-v2.6-pro        |     18 |   94% |  89% |             0.45 |          0.66 |    1.12 |             10.8 |               1.64 |           14.39 |            2% |     0% |              57k / 10.2k |
| minimax-m3           |     18 |   39% |  33% |             0.40 |          0.68 |    1.09 |             16.9 |               7.82 |          111.93 |            0% |     0% |              64k / 18.3k |
| mistral-large-4      |     18 |   78% |  72% |             0.39 |          0.62 |    1.01 |             13.2 |              10.92 |           51.92 |            0% |     2% |              46k / 10.9k |
| nemotron-3-super     |     18 |  100% |  89% |             0.39 |          0.64 |    1.03 |             11.4 |               5.03 |           15.28 |            0% |     0% |              45k / 12.2k |

### Invalid trials

- assistant, deepseek-v4.1-flash: assistant still busy ×2
- assistant, glm-5.3: assistant still busy ×3
- assistant, glm-5.3-flash: assistant still busy ×3
- assistant, kimi-k3: assistant still busy ×1
- assistant, minimax-m3: assistant still busy ×3
- assistant, mistral-large-4: assistant still busy ×5
- assistant_opt, deepseek-v4.1-flash: assistant still busy ×2
- assistant_opt, gemma4:31b: assistant still busy ×1
- assistant_opt, glm-5.3-flash: assistant still busy ×3
- assistant_opt, gpt-oss:120b: assistant still busy ×2
- assistant_opt, kimi-k2.6: assistant still busy ×1
- assistant_opt, kimi-k3: assistant still busy ×1
- assistant_opt, minimax-m3: assistant still busy ×1
- assistant_opt, mistral-large-4: assistant still busy ×3
- assistant_opt, nemotron-3-super: assistant still busy ×3
- opponent, deepseek-v4-pro:0813: opponent did not answer ×1
- opponent, glm-5.3: opponent did not answer ×1
- opponent, glm-5.3-flash: opponent did not answer ×1
- opponent, mimo-v2.6-pro: opponent did not answer ×1
- opponent, minimax-m3: opponent did not answer ×11
- opponent, mistral-large-4: opponent did not answer ×3; agent_failed ×1
