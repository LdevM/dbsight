# dbsight in one image, so a database can be inspected without a local Python.
#
#   docker build -t dbsight .
#   docker run --rm -v "$PWD:/out" dbsight html "$DATABASE_URL" -o /out/dbsight.html
#
# PostgreSQL and MySQL drivers are included (the `all` extra). SQL Server is not:
# the pyodbc wheel needs the Microsoft ODBC libraries, which would add ~200 MB.
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /work

# The package goes in from the source tree, so the image always matches the code
# in this checkout rather than whatever is on PyPI today.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install ".[all]"

# Reports land in /out, which is where the README's docker run mounts the host dir.
WORKDIR /out

ENTRYPOINT ["dbsight"]
CMD ["--help"]
