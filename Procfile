web: gunicorn ui.app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 120
worker: celery -A tasks.celery_app worker --loglevel=info --concurrency=2 --pool=prefork --without-gossip --without-mingle --without-heartbeat
