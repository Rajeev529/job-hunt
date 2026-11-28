from django.conf import settings
from django.db import models
from django.db.models import Q

User = settings.AUTH_USER_MODEL


class Profile(models.Model):
    """What this user is looking for. Used when they fetch jobs without typing keywords."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    target_keywords = models.TextField(blank=True)   # e.g. "python developer" OR "django developer"
    location = models.CharField(max_length=200, default="India")
    experience = models.CharField(max_length=20, blank=True)  # internship/entry/associate/mid-senior/director
    remote_only = models.BooleanField(default=False)
    about = models.TextField(blank=True)             # free text goals / constraints


class Job(models.Model):
    """Shared scraped LinkedIn posting (same row for all users)."""
    job_id = models.CharField(max_length=32, unique=True)
    title = models.CharField(max_length=300)
    company = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=700)
    posted_at = models.DateTimeField(null=True, blank=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SearchRun(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="runs")
    keywords = models.CharField(max_length=300)
    location = models.CharField(max_length=200, blank=True)
    hours = models.IntegerField(default=24)
    experience = models.CharField(max_length=20, blank=True)
    remote_only = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    jobs = models.ManyToManyField(Job, related_name="runs", blank=True)

    def label(self):
        bits = [self.keywords[:80], self.location, f"last {self.hours}h"]
        if self.experience:
            bits.append(self.experience)
        if self.remote_only:
            bits.append("remote")
        return " · ".join(bits)


class Application(models.Model):
    """Every job THIS user cares about: LinkedIn jobs they saved/applied AND
    applications made elsewhere (company career sites, referrals ...)."""
    STATUS = [("saved", "Saved"), ("applied", "Applied"), ("interview", "Interview"),
              ("offer", "Offer"), ("rejected", "Rejected"), ("ignored", "Ignored")]
    SOURCE = [("linkedin", "LinkedIn"), ("career_site", "Career site"),
              ("referral", "Referral"), ("other", "Other")]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="applications")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL)
    company = models.CharField(max_length=200)
    role = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=20, choices=SOURCE, default="career_site")
    url = models.URLField(max_length=700, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="applied")
    applied_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-applied_on", "-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["user", "job"], condition=Q(job__isnull=False), name="uniq_user_job")]

    def to_dict(self):
        return {"id": self.id, "company": self.company, "role": self.role,
                "source": self.source, "status": self.status,
                "applied_on": self.applied_on.isoformat() if self.applied_on else None,
                "url": self.url, "notes": self.notes,
                "linkedin_job_id": self.job.job_id if self.job_id else None}


class Resume(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="resumes")
    name = models.CharField(max_length=200)
    filename = models.CharField(max_length=300, blank=True)
    content_type = models.CharField(max_length=100, blank=True)
    file_data = models.BinaryField(null=True, blank=True)
    text = models.TextField(blank=True)               # extracted text -> Claude reads this
    is_primary = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_primary", "-created_at"]


# ---------- OAuth (so each person who adds the connector logs in as themselves) ----------
class OAuthClient(models.Model):
    client_id = models.CharField(max_length=100, unique=True)
    info = models.JSONField()


class PendingAuth(models.Model):
    id = models.CharField(max_length=64, primary_key=True)
    client_id = models.CharField(max_length=100)
    params = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class OAuthCode(models.Model):
    code = models.CharField(max_length=100, unique=True)
    client_id = models.CharField(max_length=100)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    params = models.JSONField()          # code_challenge, redirect_uri, ...
    expires_at = models.FloatField()


class AuthToken(models.Model):
    KIND = [("access", "access"), ("refresh", "refresh"), ("pat", "personal")]
    token = models.CharField(max_length=128, unique=True)
    kind = models.CharField(max_length=10, choices=KIND)
    client_id = models.CharField(max_length=100)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    expires_at = models.FloatField(null=True, blank=True)
