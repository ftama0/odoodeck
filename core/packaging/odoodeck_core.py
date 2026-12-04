"""PyInstaller entry point for the bundled core (`odoodeck-core.exe serve ...`)."""

from odoodeck.cli.main import app

if __name__ == "__main__":
    app()
