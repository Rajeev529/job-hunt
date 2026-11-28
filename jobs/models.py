from django.db import models


class Job(models.Model):
    STATUS = [
        ("new", "New"), ("saved", "Saved"), ("applied", "Applied"),
        ("interview", "Interview"), ("rejected", "Rejected"), ("ignored", "Ignored"),
    ]
    job_id = models.CharField(max_length=32, unique=True)
    title = models.CharField(max_length=300)
    company = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=700)
    posted_at = models.DateTimeField(null=True, blank=True)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="new")
    notes = models.TextField(blank=True)  # Claude / you can write tailored pitch, cover letter, follow-ups
    search_keywords = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-posted_at", "-created_at"]

    def to_dict(self, with_description=False):
        d = {
            "job_id": self.job_id, "title": self.title, "company": self.company,
            "location": self.location, "url": self.url,
            "posted_at": self.posted_at.isoformat() if self.posted_at else None,
            "status": self.status, "notes": self.notes,
        }
        if with_description:
            d["description"] = self.description
        return d


class SearchRun(models.Model):
    """One 'Fetch jobs' click. The dashboard shows only the jobs of the chosen run."""
    keywords = models.CharField(max_length=200)
    location = models.CharField(max_length=200, blank=True)
    hours = models.IntegerField(default=24)
    experience = models.CharField(max_length=20, blank=True)
    remote_only = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    jobs = models.ManyToManyField(Job, related_name="runs", blank=True)

    def label(self):
        bits = [self.keywords, self.location, f"last {self.hours}h"]
        if self.experience:
            bits.append(self.experience)
        if self.remote_only:
            bits.append("remote")
        return " · ".join(bits)
