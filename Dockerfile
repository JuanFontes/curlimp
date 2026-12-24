# syntax=docker/dockerfile:1
# Ready-to-run release runtime. Override RUNTIME_IMAGE to use a local build.
# Maintainers build the runtime with docker/Dockerfile.build.
ARG RUNTIME_IMAGE=juanfontes/curlimp:0.5.3@sha256:5b94b98916b85ceaf84eb5adde46033cd56196f8adb527c799e9bcd159610e3c
FROM ${RUNTIME_IMAGE}
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/curlimp"]
CMD ["--help"]
