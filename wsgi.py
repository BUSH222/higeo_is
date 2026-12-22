"""WSGI entry point, for Apache/mod_wsgi. Point the .wsgi file at `application`."""

from a2wsgi import ASGIMiddleware

from main import app as asgi_app

_wsgi_app = ASGIMiddleware(asgi_app)


def application(environ, start_response):
    # Hide the .wsgi script name from the app so URLs stay clean (/, /search, ...)
    environ["SCRIPT_NAME"] = ""
    return _wsgi_app(environ, start_response)
