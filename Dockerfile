# The public Orbitly demo: Orbitly in demo mode plus its own SupportGuard, in one container.
# Built from this (private) repository on the host; visitors only ever see the running demo, never the code.
FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

# SupportGuard is its own public project: take the current version of it.
RUN git clone --depth 1 https://github.com/darkito123/supportguard.git supportguard \
    && pip install --no-cache-dir -r supportguard/requirements.txt

COPY backend/requirements.txt orbitly/backend/requirements.txt
RUN pip install --no-cache-dir -r orbitly/backend/requirements.txt

COPY . orbitly

EXPOSE 8010
CMD ["sh", "orbitly/deploy/start.sh"]
