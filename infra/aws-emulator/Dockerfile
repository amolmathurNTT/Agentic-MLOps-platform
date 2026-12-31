# AWS publishes no prebuilt image. Based on the Dockerfile in the AWS Emulator User Guide,
# with a pinned version and a signature check added.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal AS download
ARG EMULATOR_VERSION=1.0.1509
ARG KEY_FINGERPRINT=98BCF336A3BE53B734E967C52E5BF49BD940F624
WORKDIR /pkg
RUN set -eu; \
    base="https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/aws-emulator-${EMULATOR_VERSION}-1-$(uname -m).rpm"; \
    curl -fsSL --retry 3 "$base" -o emulator.rpm; \
    curl -fsSL --retry 3 "$base.sig" -o emulator.rpm.sig; \
    curl -fsSL --retry 3 https://downloads.aws.com/keys/gpg/current.asc -o key.asc
# The build fails unless AWS's published key signed the package.
RUN set -eu; \
    gpg --batch --dearmor -o key.gpg key.asc; \
    gpg --batch --no-autostart --no-default-keyring --keyring ./key.gpg \
        --status-fd 1 --verify emulator.rpm.sig emulator.rpm > status.txt; \
    grep -a "VALIDSIG ${KEY_FINGERPRINT}" status.txt

FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal
RUN --mount=type=bind,from=download,source=/pkg,target=/pkg \
    rpm -i /pkg/emulator.rpm && mkdir -p /home/emulator && chown 1000 /home/emulator
USER 1000
ENV HOME=/home/emulator EMULATOR_BIND_ADDRESS=0.0.0.0 EMULATOR_TELEMETRY=off
ENTRYPOINT ["aws-emulator"]
