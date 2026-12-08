ARG GOJUDGE_VERSION=v1.13.3
FROM criyle/go-judge:${GOJUDGE_VERSION}

ARG EXTRA_PACKAGES=""
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      gcc g++ libc6-dev binutils make \
      python3 python3-pip python3-venv ca-certificates \
      ${EXTRA_PACKAGES} \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /opt
EXPOSE 5050 5051 5052
ENTRYPOINT ["/opt/go-judge"]
