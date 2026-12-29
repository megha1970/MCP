FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY backend backend
COPY gateway gateway
COPY playbooks playbooks
RUN pip install --no-cache-dir ".[redis]"
RUN useradd --create-home app && chown -R app /app
USER app
# The same image runs either service; compose picks the module.
CMD ["python", "-m", "backend"]
