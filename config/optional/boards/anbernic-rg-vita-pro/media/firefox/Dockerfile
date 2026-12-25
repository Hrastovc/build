FROM debian:trixie

ARG BUILD_UID=1000
ARG BUILD_GID=1000
ENV DEBIAN_FRONTEND=noninteractive

RUN sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates debian-keyring devscripts dpkg-dev fakeroot gpgv quilt \
    && apt-get build-dep -y firefox-esr=153.9.0esr-1~deb13u1 \
    && groupadd --gid "$BUILD_GID" builder \
    && useradd --uid "$BUILD_UID" --gid "$BUILD_GID" --create-home builder

COPY firefox/build-in-container.sh /usr/local/bin/build-vita-firefox
COPY sources.json firefox-rdd-rockchip.patch /recipe/
RUN chmod 755 /usr/local/bin/build-vita-firefox
USER builder
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/build-vita-firefox"]
