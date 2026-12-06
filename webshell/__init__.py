"""Desktop shell for the web interface.

A Qt window hosts the interface in ``webui/`` through QtWebEngine. The page talks to
Python only through :mod:`webshell.bridge`; all business logic stays in the Python
services, so the interface can be replaced without touching REDCap, storage or LLM code.
"""
