FROM beast-ide-research:opus-c669e50a AS edits
WORKDIR /tmp
COPY opus-ide.patch /tmp/opus-ide.patch
RUN mkdir -p app/routes app/kernel/execution && cp /review/app/kernel/execution/execute.py app/kernel/execution/ && cp /review/app/main.py app/ && cp /review/app/routes/crystalline_evidence.py app/routes/ && \
    echo 'a5af375775ab6be057b6393213053f9060f3910ebfcc6e5413190134c997749f  app/main.py' | sha256sum -c - && \
    echo 'fafa6ceed6a69d2f3b015874d77d55ec5c5042ba850de8421686a33f39b2779b  app/routes/crystalline_evidence.py' | sha256sum -c - && \
    echo 'a288ebe39a2c704d8c08582f790206cb2d1005a405429ae5a8e7e70d475adcab  app/kernel/execution/execute.py' | sha256sum -c - && \
    patch --batch --fuzz=0 -p1 < /tmp/opus-ide.patch
FROM beast-ide-research:opus-c669e50a
WORKDIR /review
COPY --from=edits /tmp/app/ /review/app/
COPY app/ app/
COPY evidence/ evidence/
COPY desktop-ide/ desktop-ide/
COPY model_socket.py /review/desktop-ide/native/model_socket.py

COPY tooling/ /opt/beast-ide-tools/
ENV PATH="/opt/beast-ide-tools/node_modules/.bin:${PATH}"
USER 0
RUN --mount=type=bind,source=ruff-0.14.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl,target=/tmp/ruff-0.14.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl \
    python -m pip install --no-index --no-deps /tmp/ruff-*.whl
USER 65534:65534
