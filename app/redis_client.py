import redis
from app.config import settings

client = redis.Redis.from_url(settings.redis_url, decode_responses=True)

def redis_available():
    try:
        client.ping()
        return True
    except Exception:
        return False
