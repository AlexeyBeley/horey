FROM ubuntu:24.04
ARG HOREY_FOLDER_NAME=horey

RUN apt-get update -yqq && apt-get upgrade -yqq
RUN apt-get install -y git make wget which findutils
RUN apt install -y vim
RUN apt install -y libatk1.0-0 libcups2 libgtk-3-0 libxcomposite1 libasound2t64 \
    libxcursor1 libxdamage1 libxext6 libxi6 libxrandr2 libxss1 \
    libxtst6 libpango-1.0-0 libatk-bridge2.0-0 libxt6 xvfb \
    xauth libdbus-glib-1-2 libnss3 libgbm1 jq unzip


RUN apt-get install -y python3-pip python3-full
RUN ln -s /usr/bin/python3 /usr/bin/python

# Google Chrome from Google's apt repo (amd64 only - no linux arm64 .deb exists).
# Chromedriver is NOT installed here: Selenium Manager (selenium>=4.6) downloads the
# driver matching this Chrome version at runtime, from python.
RUN [ "$(dpkg --print-architecture)" = "amd64" ] || { echo "google-chrome-stable is amd64 only"; exit 1; } && \
    wget -q -O /tmp/google-chrome-stable_current_amd64.deb \
        https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb && \
    apt-get install -y /tmp/google-chrome-stable_current_amd64.deb && \
    rm -f /tmp/google-chrome-stable_current_amd64.deb && \
    google-chrome --version

COPY free_stuff_api_config.json free_stuff_api_config.json
RUN mv free_stuff_api_config.json /opt/free_stuff_api_config.json

COPY hfrs.sqlite hfrs.sqlite
RUN mkdir -p /opt/hfrs/
RUN mv hfrs.sqlite /opt/hfrs/hfrs.sqlite

COPY ${HOREY_FOLDER_NAME} /app/horey
RUN python /app/horey/h_packager/horey/h_packager/h_packager.py install horey.free_stuff_api --pip_api_configuration /app/horey/pip_api_docker_configuration.py

# Python-managed chromedriver: Selenium Manager downloads the driver matching the installed
# Chrome into ~/.cache/selenium now, so the container does not download it on first start.
RUN python -c "from selenium.webdriver.common.selenium_manager import SeleniumManager; print(SeleniumManager().binary_paths(['--browser', 'chrome', '--browser-path', '/usr/bin/google-chrome']))"

COPY ./horey/free_stuff_api/horey/free_stuff_api/free_stuff_api_actor.py /app/free_stuff_api_actor.py
WORKDIR /app 
CMD ["python", "free_stuff_api_actor.py", "--action", "run_server", "--free_stuff_api_config_file_path", "/opt/free_stuff_api_config.json"]
