web: gunicorn "waitwise:create_app()" --bind 0.0.0.0:$PORT
worker: python -m waitwise.analyzer_consumer
release: alembic upgrade head
