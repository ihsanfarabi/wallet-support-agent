FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY wallet_agent wallet_agent
# The Evaluations page reads this report.
COPY evals/results/latest.json evals/results/latest.json
# The app creates wallet-usd.db in the working directory on first start.
RUN chown nobody /app
USER nobody
EXPOSE 8000
CMD [".venv/bin/uvicorn", "wallet_agent.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
