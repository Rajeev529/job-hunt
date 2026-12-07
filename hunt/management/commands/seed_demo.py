import datetime as dt

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from hunt import services as s
from hunt.models import Application, Job, Post, Resume, SearchRun

PASSWORD = "demo12345"


class Command(BaseCommand):
    help = "Create a demo user with realistic data (username: demo)"

    def handle(self, *a, **kw):
        U = get_user_model()
        u, _ = U.objects.get_or_create(username="demo")
        u.set_password(PASSWORD); u.save()
        s.profile_of(u); Application.objects.filter(user=u).delete(); Post.objects.filter(user=u).delete()
        Resume.objects.filter(user=u).delete()
        s.update_profile(u, '"software engineer" OR "backend developer" OR "python developer"', "India", "entry", False,
                         "Fresher, Python/Django, open to relocation.")
        s.add_resume(u, "Backend resume", "Rajeev | Python, Django, REST APIs, PostgreSQL, Docker\n"
                     "Projects: Ledger finance tracker, JobHunt MCP app.\nEducation: B.Tech CSE")
        today = timezone.localdate()
        rows = [("Zoho", "Backend Developer", 1, "career_site", "interview"), ("Razorpay", "SDE I", 1, "linkedin", "applied"),
                ("Freshworks", "Software Engineer", 2, "linkedin", "applied"), ("Swiggy", "SDE Intern", 2, "referral", "applied"),
                ("CRED", "Backend Engineer", 3, "career_site", "rejected"), ("Postman", "SDE I", 4, "linkedin", "interview"),
                ("Atlassian", "Graduate Engineer", 5, "career_site", "offer"), ("Paytm", "Python Developer", 0, "linkedin", "applied"),
                ("Meesho", "SDE Intern", 0, "linkedin", "saved"), ("Groww", "Backend Intern", 6, "career_site", "rejected")]
        for c, r, d, src, st in rows:
            Application.objects.create(user=u, company=c, role=r, source=src, status=st,
                                       applied_on=today - dt.timedelta(days=d) if st != "saved" else None,
                                       notes="Demo data")
        jobs = []
        for i, (c, t, l) in enumerate([("Zomato", "Software Engineer - Backend", "Gurugram"), ("PhonePe", "SDE 1", "Bengaluru"),
                                       ("Juspay", "Backend Developer", "Bengaluru"), ("Chargebee", "Associate Engineer", "Chennai"),
                                       ("Nykaa", "SDE Intern", "Mumbai")]):
            j, _ = Job.objects.get_or_create(job_id=f"demo{i}", defaults={
                "title": t, "company": c, "location": l, "url": "https://www.linkedin.com/jobs/",
                "posted_at": timezone.now() - dt.timedelta(hours=i + 1)})
            jobs.append(j)
        run = SearchRun.objects.create(user=u, keywords='"software engineer" OR "backend developer"',
                                       location="India", hours=24, experience="entry")
        run.jobs.add(*jobs)
        for a, h, tx, rx, cm, age in [
            ("Arsh Singh", "Founder @Stealth", "Temple | SDE & ML Engineering Interns. Apply: careers@temple.example", 13, 2, 4),
            ("Neha Rao", "Talent Partner @Acme", "We're hiring Backend Engineers (0-2 yrs). Send resume to jobs@acme.example", 27, 6, 7),
            ("Vikram Shah", "CTO @Finly", "Hiring SDE interns, remote. Apply https://finly.example/careers", 4, 1, 3),
            ("BigCo Careers", "Recruiter", "We're hiring across engineering. Apply now", 640, 80, 9)]:
            Post.objects.create(user=u, post_key=f"demo-{a}", author=a, headline=h, text=tx, reactions=rx,
                                comments=cm, is_hiring=True, posted_at=timezone.now() - dt.timedelta(hours=age),
                                emails=s.EMAIL_RE.findall(tx), url="https://www.linkedin.com/posts/demo")
        s.ensure_prompts(u)
        for n, why in [("QuickHire Staffing", "mass-posts fake openings"), ("Cashjobs Pvt Ltd", "asks for registration fee")]:
            s.add_spam_company(u, n, why)
        self.stdout.write(self.style.SUCCESS(f"Demo user ready -> username: demo  password: {PASSWORD}"))
