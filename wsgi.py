"""WSGI entry point.

Production:  gunicorn -c gunicorn.conf.py wsgi:app
Local test:  python wsgi.py   (http://127.0.0.1:8000/bull-assessment)
"""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")), debug=False)
