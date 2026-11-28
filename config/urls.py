from django.urls import path
from jobs import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("scrape/", views.scrape_form, name="scrape_form"),
    path("job/<str:job_id>/update/", views.update_form, name="update_form"),
    path("healthz", views.healthz),
    # JSON API (used by the MCP server)
    path("api/scrape", views.api_scrape),
    path("api/jobs", views.api_jobs),
    path("api/jobs/<str:job_id>", views.api_job_detail),
]
