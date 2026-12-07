from django.contrib.auth import views as auth_views
from django.urls import path
from hunt import views

urlpatterns = [
    path("healthz", views.healthz),
    path("assets/app.css", views.css),
    path("login/", auth_views.LoginView.as_view(template_name="hunt/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
    path("oauth/continue/<str:pid>/", views.oauth_continue),

    path("", views.dashboard, name="dashboard"),
    path("jobs/", views.jobs_page, name="jobs"),
    path("scrape/", views.scrape_form),
    path("job/<str:job_id>/update/", views.job_update),

    path("applications/", views.applications, name="applications"),
    path("applications/add/", views.application_add),
    path("applications/<int:pk>/update/", views.application_update),
    path("applications/<int:pk>/delete/", views.application_delete),

    path("posts/", views.posts, name="posts"),
    path("posts/find/", views.posts_find),
    path("posts/<int:pk>/update/", views.post_update),
    path("posts/<int:pk>/delete/", views.post_delete),

    path("resumes/", views.resumes, name="resumes"),
    path("resumes/upload/", views.resume_upload),
    path("resumes/<int:pk>/<str:action>/", views.resume_action),

    path("prompts/", views.prompts, name="prompts"),
    path("prompts/save/", views.prompt_save),
    path("prompts/<int:number>/delete/", views.prompt_delete),

    path("spam/", views.spam, name="spam"),
    path("spam/add/", views.spam_add),
    path("spam/<int:pk>/remove/", views.spam_remove),

    path("cleanup/", views.cleanup),

    path("connect/", views.connect, name="connect"),
    path("connect/profile/", views.profile_save),
    path("connect/token/", views.token_make),
]
