from __future__ import annotations

import httpx

from openhire.application_links import (
    ApplicationLinkVerifier,
    extract_application_url,
)
from openhire.models import (
    ApplicationLinkStatus,
    ApplicationUrlType,
    NormalizedJob,
)


def make_job(
    *,
    application_url: str | None = "https://jobs.lever.co/acme/123/apply",
    job_posting_url: str | None = "https://jobs.lever.co/acme/123",
    job_title: str = "Backend Developer Intern",
) -> NormalizedJob:
    return NormalizedJob(
        external_job_id="123",
        job_title=job_title,
        job_posting_url=job_posting_url,
        application_url=application_url,
    )


def form_page(title: str = "Backend Developer Intern") -> str:
    return (
        "<html><body>"
        f"<h1>{title}</h1>"
        "<p>Apply for this job</p>"
        "<form id='application_form' action='/apply'>"
        "<input name='first_name'><input name='last_name'>"
        "<input name='email' type='email'>"
        "<input name='resume' type='file'>"
        "<button type='submit'>Submit application</button>"
        "</form></body></html>"
    )


def build_verifier(**overrides) -> ApplicationLinkVerifier:
    values = {
        "timeout": 1.0,
        "max_retries": 0,
        "backoff_base": 0.0,
        "backoff_max": 0.0,
        "jitter": 0.0,
    }
    values.update(overrides)
    return ApplicationLinkVerifier(**values)


async def test_extract_lever_apply_url() -> None:
    extracted = extract_application_url(
        {
            "applyUrl": "https://jobs.lever.co/acme/123/apply",
            "hostedUrl": "https://jobs.lever.co/acme/123",
        },
        "lever",
    )

    assert extracted.url == "https://jobs.lever.co/acme/123/apply"
    assert extracted.url_type is ApplicationUrlType.DIRECT


async def test_extract_ashby_apply_url() -> None:
    extracted = extract_application_url(
        {"applyUrl": "https://jobs.ashbyhq.com/acme/123/application"},
        "ashby",
    )

    assert extracted.url == "https://jobs.ashbyhq.com/acme/123/application"
    assert extracted.url_type is ApplicationUrlType.DIRECT


async def test_extract_apply_url_on_another_provider_is_external() -> None:
    extracted = extract_application_url(
        {
            "applyUrl": "https://boards.greenhouse.io/acme/jobs/123",
            "hostedUrl": "https://jobs.lever.co/acme/123",
        },
        "lever",
    )

    assert extracted.url == "https://boards.greenhouse.io/acme/jobs/123"
    assert extracted.url_type is ApplicationUrlType.EXTERNAL


async def test_extract_greenhouse_absolute_url_is_same_page() -> None:
    extracted = extract_application_url(
        {"absolute_url": "https://boards.greenhouse.io/acme/jobs/123"},
        "greenhouse",
    )

    assert extracted.url == "https://boards.greenhouse.io/acme/jobs/123"
    assert extracted.url_type is ApplicationUrlType.SAME_PAGE


async def test_missing_structured_url_is_unresolved() -> None:
    job = make_job(application_url=None)
    verifier = build_verifier()

    check = await verifier.verify(
        job, ats_platform="lever", raw_job={"hostedUrl": "https://jobs.lever.co/acme/123"}
    )

    assert check.application_status is ApplicationLinkStatus.UNRESOLVED
    assert check.application_url is None
    assert check.application_url_type is ApplicationUrlType.UNRESOLVED
    assert check.notes


async def test_verified_direct_url() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert calls == ["https://jobs.lever.co/acme/123/apply"]
    assert check.application_status is ApplicationLinkStatus.VERIFIED
    assert check.verification_status == "verified"
    assert check.http_status == 200
    assert check.application_url == "https://jobs.lever.co/acme/123/apply"
    assert check.final_url == "https://jobs.lever.co/acme/123/apply"


async def test_redirect_captures_final_url_without_overwriting_original() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apply"):
            return httpx.Response(
                302,
                headers={"Location": "https://jobs.lever.co/acme/123/apply/final"},
            )
        return httpx.Response(200, text=form_page())

    job = make_job()
    original = job.application_url
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(job, client=client)

    assert check.application_status is ApplicationLinkStatus.VERIFIED
    assert check.application_url == original
    assert check.final_url == "https://jobs.lever.co/acme/123/apply/final"
    assert check.final_application_url == check.final_url
    assert check.http_status == 200
    assert job.application_url == original


async def test_login_page_returning_200_is_login_required() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<html><body><h1>Sign in to continue</h1>"
                "<form><input name='email'><input type='password'></form>"
                "</body></html>"
            ),
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.LOGIN_REQUIRED
    assert check.verification_status == "login_required"


async def test_login_heading_without_password_is_login_required() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html><body><h1>Login</h1><p>Enter your account.</p></body></html>",
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.LOGIN_REQUIRED


async def test_sign_in_path_is_login_required() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apply"):
            return httpx.Response(
                302, headers={"Location": "https://jobs.lever.co/users/sign_in"}
            )
        return httpx.Response(200, text="<html><body>Welcome</body></html>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.LOGIN_REQUIRED


async def test_login_redirect_is_login_required() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apply"):
            return httpx.Response(
                302, headers={"Location": "https://jobs.lever.co/login"}
            )
        return httpx.Response(200, text="<html><body>Sign in</body></html>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.LOGIN_REQUIRED
    assert check.final_url == "https://jobs.lever.co/login"


async def test_closed_job_page_returning_200_is_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<html><body><h1>Backend Developer Intern</h1>"
                "<p>This job is no longer accepting applications.</p>"
                "</body></html>"
            ),
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.CLOSED
    assert check.verification_status == "closed"


async def test_429_is_rate_limited_not_dead() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.RATE_LIMITED
    assert check.http_status == 429


async def test_403_is_inconclusive_not_dead() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.INCONCLUSIVE
    assert check.http_status == 403


async def test_404_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="Not found")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.UNAVAILABLE
    assert check.http_status == 404


async def test_410_gone_is_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410, text="Gone")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.CLOSED
    assert check.http_status == 410


async def test_greenhouse_same_page_form_is_confirmed() -> None:
    job = make_job(
        application_url=None,
        job_posting_url="https://boards.greenhouse.io/acme/jobs/123",
    )
    raw_job = {"absolute_url": "https://boards.greenhouse.io/acme/jobs/123"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(
            job, ats_platform="greenhouse", raw_job=raw_job, client=client
        )

    assert check.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert check.application_url_type is ApplicationUrlType.SAME_PAGE
    assert check.http_status == 200


async def test_greenhouse_host_is_inferred_as_same_page_without_platform() -> None:
    job = make_job(
        application_url="https://boards.greenhouse.io/acme/jobs/123",
        job_posting_url="https://boards.greenhouse.io/acme/jobs/123",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(job, client=client)

    assert check.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert check.application_url_type is ApplicationUrlType.SAME_PAGE


async def test_greenhouse_same_page_without_form_is_inconclusive() -> None:
    job = make_job(
        application_url=None,
        job_posting_url="https://boards.greenhouse.io/acme/jobs/123",
    )
    raw_job = {"absolute_url": "https://boards.greenhouse.io/acme/jobs/123"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>Careers overview</body></html>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(
            job, ats_platform="greenhouse", raw_job=raw_job, client=client
        )

    assert check.application_status is ApplicationLinkStatus.INCONCLUSIVE
    assert check.application_url_type is ApplicationUrlType.SAME_PAGE


async def test_external_portal_redirect_is_classified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apply"):
            return httpx.Response(
                302,
                headers={
                    "Location": "https://acme.wd1.myworkdayjobs.com/en-US/External/job/123"
                },
            )
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.EXTERNAL_PORTAL
    assert check.final_url == "https://acme.wd1.myworkdayjobs.com/en-US/External/job/123"


async def test_application_url_on_another_provider_is_external_portal() -> None:
    job = make_job(
        application_url="https://boards.greenhouse.io/acme/jobs/123",
        job_posting_url="https://jobs.lever.co/acme/123",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(job, client=client)

    assert check.application_status is ApplicationLinkStatus.EXTERNAL_PORTAL
    assert check.application_url_type is ApplicationUrlType.EXTERNAL


async def test_generic_careers_redirect_is_inconclusive() -> None:
    job = make_job(application_url="https://acme.com/jobs/123/apply")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apply"):
            return httpx.Response(302, headers={"Location": "https://acme.com/careers"})
        return httpx.Response(200, text="<html><body><h1>Careers</h1></body></html>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(job, client=client)

    assert check.application_status is ApplicationLinkStatus.INCONCLUSIVE
    assert check.final_url == "https://acme.com/careers"


async def test_timeout_is_inconclusive() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(make_job(), client=client)

    assert check.application_status is ApplicationLinkStatus.INCONCLUSIVE
    assert check.notes


async def test_raw_apply_url_is_used_when_job_has_none() -> None:
    job = make_job(application_url=None)
    raw_job = {"applyUrl": "https://jobs.lever.co/acme/123/apply"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await build_verifier().verify(
            job, ats_platform="lever", raw_job=raw_job, client=client
        )

    assert check.application_url == "https://jobs.lever.co/acme/123/apply"
    assert check.application_status is ApplicationLinkStatus.VERIFIED


async def test_verify_application_url_accepts_a_bare_url() -> None:
    from openhire.application_links import verify_application_url

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        check = await verify_application_url(
            "https://jobs.lever.co/acme/123/apply",
            job_title="Backend Developer Intern",
            verifier=build_verifier(),
            client=client,
        )

    assert check.application_status is ApplicationLinkStatus.VERIFIED
    assert check.application_url == "https://jobs.lever.co/acme/123/apply"


async def test_verify_jobs_creates_its_own_client(monkeypatch) -> None:
    jobs = [make_job(), make_job()]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    original_client = httpx.AsyncClient

    def factory(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    checks = await build_verifier().verify_jobs(jobs)

    assert len(checks) == 2
    assert all(
        check.application_status is ApplicationLinkStatus.VERIFIED for check in checks
    )


async def test_verify_jobs_returns_one_result_per_job() -> None:
    jobs = [make_job(), make_job(), make_job()]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=form_page())

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        checks = await build_verifier().verify_jobs(jobs, client=client)

    assert len(checks) == 3
    assert all(
        check.application_status is ApplicationLinkStatus.VERIFIED for check in checks
    )


async def test_custom_greenhouse_gh_jid_handles_bot_blocked_corporate_frontend() -> None:
    rubrik_url = "https://www.rubrik.com/company/careers/departments/job.2146030?gh_jid=2146030"
    job = make_job(
        application_url=rubrik_url,
        job_posting_url=rubrik_url,
        job_title="Software Engineer",
    )

    def handler_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Cloudflare challenge")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_403)) as client:
        check = await build_verifier().verify(
            job, ats_platform="greenhouse", client=client
        )

    assert check.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert check.application_url_type is ApplicationUrlType.SAME_PAGE
    assert check.http_status == 403
    assert check.application_url == rubrik_url

    def handler_404(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="Not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_404)) as client:
        dead_check = await build_verifier().verify(
            job, ats_platform="greenhouse", client=client
        )
    assert dead_check.application_status is ApplicationLinkStatus.UNAVAILABLE


async def test_smartrecruiters_and_zohorecruit_official_200_are_verified() -> None:
    sr_url = "https://jobs.smartrecruiters.com/AcmeCo/744000123"
    sr_job = make_job(
        application_url=sr_url,
        job_posting_url=sr_url,
        job_title="Backend Developer",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body><main>Job details loaded via JS</main></body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        sr_check = await build_verifier().verify(
            sr_job, ats_platform="smartrecruiters", client=client
        )
        assert sr_check.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION

        zr_url = "https://cheq.zohorecruit.in/jobs/Careers/99100"
        zr_job = make_job(
            application_url=zr_url,
            job_posting_url=zr_url,
            job_title="SDE Intern",
        )
        zr_check = await build_verifier().verify(
            zr_job, ats_platform="zohorecruit", client=client
        )
        assert zr_check.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION


async def test_smartrecruiters_oga_true_200_and_403_fallback_classify_as_same_page() -> None:
    posting = "https://jobs.smartrecruiters.com/BoschGroup/744000164-backend-engineer"
    oga_url = f"{posting}?oga=true"
    job = make_job(
        application_url=oga_url,
        job_posting_url=posting,
        job_title="Backend Engineer",
    )

    def direct_200_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body><h1>Backend Engineer</h1></body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(direct_200_handler)) as client:
        check_200 = await build_verifier().verify(job, ats_platform="smartrecruiters", client=client)
    assert check_200.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert check_200.application_url == oga_url

    def oga_403_fallback_200_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "oga=true" in url:
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, text="<html><body><main>Job details</main></body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(oga_403_fallback_200_handler)) as client:
        check_fallback = await build_verifier().verify(
            job, ats_platform="smartrecruiters", client=client
        )
    assert check_fallback.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert check_fallback.http_status == 200
    assert check_fallback.application_url == oga_url
    assert check_fallback.final_url == posting
