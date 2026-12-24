# syntax=docker/dockerfile:1
# Ready-to-run release runtime. Override RUNTIME_IMAGE to use a local build.
# Maintainers build the runtime with docker/Dockerfile.build.
ARG RUNTIME_IMAGE=juanfontes/curlimp:0.5.4@sha256:f45b5cebd628e5fe4ba2679e0e26c27ee781c500459daa2be4769c84ad30d1fe
FROM ${RUNTIME_IMAGE}
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/curlimp"]
CMD ["--help"]
