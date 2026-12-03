web: gunicorn "waitwise:create_app()" --bind 0.0.0.0:$PORT
release: alembic upgrade head
