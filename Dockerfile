FROM python:3.12-slim

WORKDIR /app
COPY scripts ./scripts
COPY tools ./tools
COPY tests ./tests

# fixture + demo output are built at image build time to keep the image self-checking
RUN python3 tools/make_fixture.py && \
    python3 scripts/demo_build.py --input tests/fixtures/sample.epub --output out/demo.epub

ENTRYPOINT ["python3", "scripts/demo_build.py"]
