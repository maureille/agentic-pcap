FROM kalilinux/kali-rolling:latest

ENV DEBIAN_FRONTEND=noninteractive
ENV PATH="/root/.local/bin:${PATH}"

RUN echo "wireshark-common wireshark-common/install-setuid boolean false" \
        | debconf-set-selections \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        bc \
        binutils \
        bsdextrautils \
        build-essential \
        ca-certificates \
        coreutils \
        curl \
        debianutils \
        default-mysql-client \
        dnsutils \
        file \
        findutils \
        gawk \
        git \
        grep \
        htop \
        iputils-ping \
        jq \
        less \
        moreutils \
        nano \
        netcat-openbsd \
        nodejs \
        npm \
        openssh-client \
        perl \
        pipx \
        procps \
        psmisc \
        python3 \
        python3-pip \
        python3-venv \
        ripgrep \
        rsync \
        screen \
        sed \
        sqlite3 \
        sshpass \
        tcpdump \
        time \
        tshark \
        util-linux \
        vim \
        wget \
        wireshark-common \
        xxd \
        zsh \
    && npm install --global opencode-ai \
    && pipx install huggingface_hub \
    && npm cache clean --force \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN install -d -m 0700 /root/.ssh

WORKDIR /workspace

CMD ["/bin/bash"]
