"""
Celery configuration for corporate_erp project.

Single Source of Truth: All CELERY_* settings (broker, backend, routes, queues,
eager mode, and beat schedule) are loaded exclusively from Django settings.
"""

import os
from celery import Celery

# Set the default Django settings module for the 'celery' program.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'corporate_erp.settings')

app = Celery('corporate_erp')

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
app.config_from_object('django.conf:settings', namespace='CELERY')

# Load task modules from all registered Django apps.
app.autodiscover_tasks()


@app.task(bind=True)
def debug_task(self):
    """Debug task for testing Celery configuration"""
    print(f'Request: {self.request!r}')
