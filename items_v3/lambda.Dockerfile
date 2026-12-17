# The shared docker-build-and-push action passes --build-arg pythonversion,
# read from .python-version. The default keeps a plain `docker build` working.
ARG pythonversion=3.12
FROM public.ecr.aws/lambda/python:${pythonversion} AS items_v3

LABEL maintainer="Wellcome Collection <digital@wellcomecollection.org>"

# Set working directory
WORKDIR /app

# Copy dependency files
COPY pyproject.toml uv.lock ./

# Install uv, and git for the folio-inventory dependency, which is pinned to a
# catalogue-pipeline commit. The base pins its AL2023 release, so take the latest
# packages to include security fixes.
RUN pip install --no-cache-dir uv==0.13.7 \
    && dnf upgrade -y --releasever=latest \
    && dnf install -y --releasever=latest git && dnf clean all

# Install dependencies before the source, so the layer survives source changes.
# --locked fails the build if uv.lock is out of date with pyproject.toml.
RUN uv export --locked --no-default-groups --no-emit-project -o requirements.txt \
    && uv pip install --system --no-cache -r requirements.txt

# Copy application source code. The modules in src/ are imported as top-level
# modules, so the contents of src/ go directly into the task root.
COPY src/ ${LAMBDA_TASK_ROOT}

# The commit this image was built from, for the manifest Backplane reads: a
# running container has no repository to ask. Declared last because the value
# changes every build, and anything after it would be rebuilt every time. A
# plain `docker build` without the argument leaves it empty rather than failing.
ARG BUILD_COMMIT
ENV BUILD_COMMIT=$BUILD_COMMIT

CMD [ "handler.handler" ]
