from django.contrib.auth import views as auth_views
from django.urls import path
from hunt import views

urlpatterns = [
    path("healthz", views.healthz),
    path("login/", auth_views.LoginView.as_view(template_name="hunt/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
    path("oauth/continue/<str:pid>/", views.oauth_continue),

    path("", views.dashboard, name="dashboard"),
    path("scrape/", views.scrape_form),
    path("job/<str:job_id>/update/", views.job_update),

    path("applications/", views.applications, name="applications"),
    path("applications/add/", views.application_add),
    path("applications/<int:pk>/update/", views.application_update),
    path("applications/<int:pk>/delete/", views.application_delete),

    path("resumes/", views.resumes, name="resumes"),
    path("resumes/upload/", views.resume_upload),
    path("resumes/<int:pk>/<str:action>/", views.resume_action),

    path("connect/", views.connect, name="connect"),
    path("connect/profile/", views.profile_save),
    path("connect/token/", views.token_make),
]
