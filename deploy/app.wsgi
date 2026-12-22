# MOVE THIS FILE TO ~/hostname.nichost.ru/docs

import os, sys, site

# Change the hosting login (h618135830) to your own
PROJECT_DIR = os.path.expanduser("~h618135830/higeo_is")

# Use the project's uv venv and make the project importable
site.addsitedir(os.path.join(PROJECT_DIR, ".venv/lib/python3.8/site-packages"))
sys.path.insert(0, PROJECT_DIR)

# Relative paths (static/uploads, templates/, static/, .env) resolve from here
os.chdir(PROJECT_DIR)

from wsgi import application as _higeo_app

def application(environ, start_response):
    # The hosting front-end terminates HTTPS; tell the app so generated URLs use https://
    environ["wsgi.url_scheme"] = "https"
    return _higeo_app(environ, start_response)
