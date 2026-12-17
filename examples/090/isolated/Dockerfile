FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive QT_QPA_PLATFORM=offscreen PYTHONUTF8=1
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get -o Acquire::Retries=3 update
COPY packages.py /tmp/packages.py
RUN --mount=type=cache,target=/var/cache/apt/archives,sharing=locked python -u /tmp/packages.py
RUN python -m pip install --no-cache-dir "mcp>=1.30.0,<2" "pillow>=10" "numpy>=1.23" "pypdf>=5,<8"
RUN /usr/bin/python3 -c "from qgis.core import Qgis; from osgeo import gdal; print(Qgis.QGIS_VERSION)"
ENV PYTHONDONTWRITEBYTECODE=1 GISMAP_BACKEND=headless GISMAP_WORKER_POOL=1
WORKDIR /work
