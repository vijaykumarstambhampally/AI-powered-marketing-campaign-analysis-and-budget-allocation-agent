# Marketing Campaign Budget & Creative Agent

An AI-powered marketing campaign analysis and budget allocation agent built using Python and Google Gemini. The system analyses campaign performance, evaluates advertising creatives, compares A/B tests, and generates evidence-based budget allocation recommendations while respecting client-defined constraints.

## Project Overview

Marketing teams need to decide how to distribute budgets across campaigns, advertising platforms, and creative variations. This project addresses that challenge through an AI agent that retrieves campaign information, analyses performance data, inspects advertising creatives, and produces structured campaign plans.

The system also includes an independent evaluator to assess the quality of generated recommendations.

## Key Features

- **Campaign Analysis:** Retrieves client briefs, campaign objectives, budgets, and performance metrics.
- **Creative Inspection:** Uses Gemini multimodal capabilities to inspect image and video advertising creatives.
- **A/B Test Comparison:** Analyses completed experiments and proposes feasible future tests.
- **Budget Allocation:** Generates campaign budget recommendations based on performance evidence and client constraints.
- **Constraint Validation:** Checks budget reconciliation, spending limits, secondary metric thresholds, and campaign eligibility.
- **Independent Evaluation:** Evaluates evidence retrieval, reasoning quality, and decision compliance.
- **Usage Tracking:** Records API calls, token usage, and estimated API costs.

## Technology Stack

- Python 3.10+
- Google Gemini API
- SQLite
- Requests
- JSON and CSV
- Multimodal AI processing

## Project Architecture

| File / Module | Responsibility |
|---|---|
| `config.py` | Loads environment configuration, model settings, pricing information, and file paths. |
| `db_tools.py` | Provides SQLite query tools, campaign brief retrieval, performance analysis, A/B test aggregation, and deterministic plan validation. |
| `media_inspector.py` | Inspects image and video creatives using Gemini multimodal capabilities and caches descriptions. |
| `llm_client.py` | Handles Gemini API requests, function calling, retries, and token/cost logging. |
| `prompts.py` | Contains the agent's instructions and prompt definitions. |
| `agent.py` | Implements the multi-turn tool-using agent and generates campaign plans. |
| `evaluator.py` | Independently evaluates campaign recommendations across evidence, reasoning, and decision quality. |
| `evaluation/main.py` | Runs the independent evaluation process. |
| `usage_reporter.py` | Generates API usage and estimated cost reports. |

## System Workflow

1. Load campaign requests and configuration.
2. Retrieve the relevant client brief and campaign information.
3. Analyse historical and current campaign performance.
4. Compare available advertising and A/B test results.
5. Inspect relevant image and video creatives.
6. Generate evidence-based budget allocation recommendations.
7. Validate the generated plans against campaign constraints.
8. Produce structured output in CSV format.
9. Run the independent evaluator and generate usage reports.

## Setup and Installation

### Prerequisites

- Python 3.10 or later
- Google Gemini API key
- Internet connection

### 1. Clone the Repository

```bash
git clone YOUR_GITHUB_REPOSITORY_URL
cd YOUR_REPOSITORY_NAME
```

### 2. Install Dependencies

```bash
pip install -r code/requirements.txt
```

### 3. Configure Environment Variables

Copy `code/.env.example` to `.env` in the repository root (or place the configuration inside `code/`).

Add your Gemini API configuration:

```env
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_MEDIA_MODEL=gemini-3.5-flash-lite
MAX_WORKERS=3
```

**Important:** Never upload your actual API key or `.env` file to GitHub.

## Running the Project

Run the following command from the repository root:

```bash
python code/main.py
```

### Available Options

```bash
python code/main.py --model gemini-3.5-flash-lite
```

```bash
python code/main.py --workers 3
```

```bash
python code/main.py --resume
```

```bash
python code/main.py --sample
```

## Output Files

The project generates the following outputs:

| Output | Description |
|---|---|
| `output.csv` | Structured campaign budget allocation recommendations. |
| `code/traces/` | Individual campaign case traces. |
| `code/evaluation/evaluation.md` | Independent evaluation results for scored cases. |
| `code/evaluation/usage_report.md` | API usage, token consumption, and estimated cost report. |

## Evaluation Framework

The independent evaluator assesses the generated campaign plans across three main dimensions.

### 1. Evidence

- Campaign data retrieval.
- Source ID grounding and citations.
- Historical data cutoff compliance.

### 2. Reasoning

- Independent metric recomputation using SQLite.
- A/B test comparison coverage.
- Test feasibility checks.

### 3. Decision

- Budget reconciliation.
- Campaign and advertising eligibility.
- Spending caps and advertising limits.
- Secondary metric constraints.
- Minimum outcome and indivisible block rules.

To run the evaluator separately:

```bash
python code/evaluation/main.py
```

## Reproducibility

The agent uses `temperature=0.0` and deterministic SQLite queries and validation checks. Media inspection results are cached to reduce repeated API usage.

Minor differences in generated creative proposals and explanations may occur across different model runs.

## Security

- API keys are stored in environment variables.
- Do not commit `.env` files or credentials.
- Review datasets and generated traces before publishing.
- Follow the applicable hackathon rules when sharing challenge-provided materials.

## Project Purpose

This project demonstrates the application of AI agents, tool calling, multimodal analysis, database querying, deterministic validation, and independent evaluation to a practical marketing budget allocation problem.
