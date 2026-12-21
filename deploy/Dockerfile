FROM docker.m.daocloud.io/library/postgres@sha256:d37cf83f425854e3332fe14def56d7f1562ee512fe7b7888b9754e3b62d32a85 AS pgtools
RUN mkdir -p /tools/lib /tools/bin \
    && cp /usr/lib/postgresql/17/bin/pg_dump /usr/lib/postgresql/17/bin/pg_restore /tools/bin/ \
    && ldd /tools/bin/* | awk '/=> \/.*\.so/ {print $3}' | sort -u | xargs cp -L -t /tools/lib/ \
    && for tool in pg_dump pg_restore; do \
         printf '#!/bin/sh\nexec env LD_LIBRARY_PATH=/opt/pg17/lib /opt/pg17/bin/%s "$@"\n' "$tool" > "/tools/$tool"; \
         chmod +x "/tools/$tool"; \
       done

FROM docker.m.daocloud.io/library/python@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS dependencies
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_LINK_MODE=copy
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.13.16
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM docker.m.daocloud.io/library/python@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:/opt/pg17:$PATH"
COPY --from=dependencies /app/.venv /app/.venv
COPY --from=pgtools /tools /opt/pg17
RUN pg_dump --version | grep ' 17\.' && pg_restore --version | grep ' 17\.'
COPY manage.py ./
COPY config ./config
COPY apps ./apps
COPY templates ./templates
COPY static ./static
COPY contracts ./contracts
COPY fixtures ./fixtures
COPY deploy/entrypoint.sh /entrypoint.sh

RUN sed -i 's/\r$//' /entrypoint.sh \
    && chmod +x /entrypoint.sh

EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
