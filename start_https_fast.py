import os
import sys

# Windows/Streamlit network cleanup fix:
# A browser/phone closing an HTTPS/WebSocket connection can cause Windows
# Proactor transport shutdown to raise WinError 10054.  This is a benign
# client disconnect, but Python prints it as an exception from the event-loop
# callback.  Suppress only that specific connection-reset during transport
# cleanup; do not change normal connection/error handling.
if sys.platform == "win32":
    try:
        import asyncio.proactor_events as _pe
        _original_call_connection_lost = _pe._ProactorBasePipeTransport._call_connection_lost

        def _safe_call_connection_lost(self, *args, **kwargs):
            try:
                return _original_call_connection_lost(self, *args, **kwargs)
            except ConnectionResetError as exc:
                if getattr(exc, "winerror", None) == 10054 or getattr(exc, "errno", None) == 10054:
                    return None
                raise

        _pe._ProactorBasePipeTransport._call_connection_lost = _safe_call_connection_lost
    except Exception:
        # Never prevent Streamlit from starting if the private asyncio class
        # changes in a future Python release.
        pass

from streamlit.web import cli as stcli

if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    sys.argv = [
        "streamlit", "run", "app.py",
        "--server.address=0.0.0.0",
        "--server.port=8502",
        "--server.sslCertFile=.https\\server.crt",
        "--server.sslKeyFile=.https\\server.key",
    ]
    raise SystemExit(stcli.main())
