FROM python:3.14-slim-bookworm

ENV TZ=Etc/UTC
ENV DEBIAN_FRONTEND=noninteractive


COPY . .

RUN python -m pip install --no-cache-dir .

EXPOSE 8080

ENTRYPOINT ["python", "horey/bot_server/bot_server.py"]
