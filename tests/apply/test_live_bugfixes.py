"""Regression tests for Tier-1 live bugfixes: Lever cards/org, Ashby closed/redirect, Zoho crux/lyte-*."""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import async_playwright

from openhire_apply.answer_resolver import AnswerResolver
from openhire_apply.ats import AshbyApplyAdapter, ZohoRecruitApplyAdapter
from openhire_apply.field_extractor import extract_form_fields
from openhire_apply.models import AttemptStatus, CandidateJob, CandidateProfile, FieldType, FormField, ResolutionTier, RunMode
from openhire_apply.runner import run_job_application
from openhire_apply.state_db import ApplyStateDB


async def test_lever_custom_cards_and_org_extraction_and_resolution(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    html_file = tmp_path / "lever_cards.html"
    html_file.write_text(
        """<!DOCTYPE html><html><body><form>
        <li class="application-question"><label><div class="application-label">Current company <span class="required">\u2731</span></div><div class="application-field"><input type="text" name="org" required></div></label></li>
        <li class="application-question custom-question"><div><div class="application-label full-width text"><div class="text">Current CTC<span class="required">\u2731</span></div></div><div class="application-field full-width required-field"><input required class="card-field-input" type="text" placeholder="Type your response" name="cards[abc][field0]"></div></div></li>
        <li class="application-question custom-question"><div><div class="application-label full-width textarea"><div class="text">Expected CTC<span class="required">\u2731</span></div></div><div class="application-field full-width required-field"><textarea class="card-field-input" name="cards[abc][field1]" required></textarea></div></div></li>
        <li class="application-question custom-question"><div><div class="application-label full-width textarea"><div class="text">Notice Period<span class="required">\u2731</span></div></div><div class="application-field full-width required-field"><textarea class="card-field-input" name="cards[abc][field2]" required></textarea></div></div></li>
        </form></body></html>""",
        encoding="utf-8",
    )

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            await page.goto(html_file.resolve().as_uri())
            fields = await extract_form_fields(page)
        finally:
            await browser.close()

    by_name = {f.name: f for f in fields}
    assert by_name["org"].label == "Current company"
    assert by_name["org"].required is True
    assert by_name["cards[abc][field0]"].label == "Current CTC"
    assert by_name["cards[abc][field0]"].required is True
    assert by_name["cards[abc][field1]"].label == "Expected CTC"
    assert by_name["cards[abc][field2]"].label == "Notice Period"

    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    job = CandidateJob(job_url="https://jobs.lever.co/hevodata/1", application_url="https://jobs.lever.co/hevodata/1/apply")

    res_org = await resolver.resolve_field(by_name["org"], job)
    res_cur = await resolver.resolve_field(by_name["cards[abc][field0]"], job)
    res_exp = await resolver.resolve_field(by_name["cards[abc][field1]"], job)
    res_not = await resolver.resolve_field(by_name["cards[abc][field2]"], job)

    assert res_org.tier == ResolutionTier.PROFILE and res_org.effective_value == "Student / Fresher"
    assert res_cur.tier == ResolutionTier.PROFILE and res_cur.effective_value == "0"
    assert res_exp.tier == ResolutionTier.PROFILE and res_exp.effective_value == "800000"
    assert res_not.tier == ResolutionTier.PROFILE and res_not.effective_value == "0"


async def test_ashby_overview_redirects_to_application_and_detects_board_root_closed() -> None:
    adapter = AshbyApplyAdapter()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        try:
            # 1. Overview URL automatically routes to /application
            await page.route(
                "https://jobs.ashbyhq.com/parspec/job-123/application",
                lambda r: r.fulfill(
                    status=200,
                    content_type="text/html",
                    body="<html><body><form><label for='n'>Name</label><input id='n' type='text'/></form></body></html>",
                ),
            )
            await adapter.open_form(page, "https://jobs.ashbyhq.com/parspec/job-123")
            assert page.url.endswith("/application")
            assert adapter._closed_reason is None

            # 2. Redirect back to board root triggers closed_or_filled
            await page.route(
                "https://jobs.ashbyhq.com/parspec/closed-999/application",
                lambda r: r.fulfill(status=302, headers={"Location": "https://jobs.ashbyhq.com/parspec"}),
            )
            await page.route(
                "https://jobs.ashbyhq.com/parspec",
                lambda r: r.fulfill(status=200, content_type="text/html", body="<html><body><h1>Parspec Jobs</h1></body></html>"),
            )
            adapter2 = AshbyApplyAdapter()
            await adapter2.open_form(page, "https://jobs.ashbyhq.com/parspec/closed-999")
            assert adapter2._closed_reason is not None
        finally:
            await browser.close()


async def test_zoho_crux_lyte_extraction_and_dry_run(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    html_file = tmp_path / "zoho_lyte.html"
    html_file.write_text(
        """<!DOCTYPE html><html><body>
        <form id="zr-lyte-form" novalidate>
          <div class="field"><label for="zr_res">Resume *</label><input type="file" id="zr_res" required></div>
          <crux-text-component id="rec-form_1" cx-prop-label="First Name" cx-prop-mandatory="true">
            <lyte-input><input type="text" id="inp_fn"></lyte-input>
          </crux-text-component>
          <crux-email-component id="rec-form_2" cx-prop-label="Email" cx-prop-mandatory="true">
            <lyte-input><input type="email" id="inp_em"></lyte-input>
          </crux-email-component>
          <crux-picklist-component id="rec-form_3" cx-prop-label="Gender" cx-prop-mandatory="true">
            <lyte-dropdown id="dd_gender">
              <div class="lyteDropButton" role="combobox" aria-controls="dd_gender_list">Select</div>
              <div id="dd_gender_list" role="listbox" style="display:none;">
                <lyte-drop-item class="lyteDropItem">Male</lyte-drop-item>
                <lyte-drop-item class="lyteDropItem">Female</lyte-drop-item>
              </div>
            </lyte-dropdown>
          </crux-picklist-component>
          <button type="submit" id="zr-sub">Submit Application</button>
        </form>
        <script>
          const dd = document.getElementById("dd_gender");
          const btn = dd.querySelector(".lyteDropButton");
          const list = document.getElementById("dd_gender_list");
          btn.addEventListener("click", () => { list.style.display = "block"; });
          list.querySelectorAll("lyte-drop-item").forEach(it => {
            it.addEventListener("click", (e) => {
              e.stopPropagation();
              btn.textContent = it.textContent.trim();
              list.style.display = "none";
            });
          });
        </script>
        </body></html>""",
        encoding="utf-8",
    )

    url = html_file.resolve().as_uri()
    job = CandidateJob(job_url=url, application_url=url, ats_platform="zohorecruit", company_name="Zoho Lyte", job_title="Backend")
    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=sample_profile,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=100,
    )
    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    assert audit.submit_clicked is False
    by_label = {e.field_label: e for e in audit.fields}
    assert by_label["First Name"].filled_value == "Aarav"
    assert by_label["Email"].filled_value == "aarav.sharma@example.com"
    assert by_label["Gender"].filled_value == "Male"


async def test_delayed_resume_autoparse_waits_for_dynamic_experience_section(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    tmp_path: Path,
) -> None:
    html_file = tmp_path / "delayed_parse.html"
    html_file.write_text(
        """<!DOCTYPE html><html><body>
        <form id="delayed-form" novalidate>
          <div class="field"><label for="res">Resume *</label><input type="file" id="res" required></div>
          <div class="keka-spinner" id="sp" style="display:none;">Parsing...</div>
          <div class="field"><label for="fn">Full Name *</label><input type="text" id="fn" required></div>
          <div id="dyn-exp"></div>
          <button type="submit">Submit</button>
        </form>
        <script>
          document.getElementById("res").addEventListener("change", (ev) => {
            if (!ev.target.files || !ev.target.files.length) return;
            document.getElementById("sp").style.display = "block";
            setTimeout(() => {
              document.getElementById("fn").value = "Wrong Parsed";
              const wrap = document.getElementById("dyn-exp");
              wrap.innerHTML = '<div class="field"><label for="exp_city">Location</label><input type="text" id="exp_city" value="OldCity"></div>';
              document.getElementById("sp").style.display = "none";
            }, 1500);
          });
        </script>
        </body></html>""",
        encoding="utf-8",
    )

    url = html_file.resolve().as_uri()
    job = CandidateJob(job_url=url, application_url=url, ats_platform="keka", company_name="SlowParse", job_title="Backend")
    audit = await run_job_application(
        job,
        mode=RunMode.DRY_RUN,
        profile=sample_profile,
        state_db=temp_state_db,
        headless=True,
        artifacts_dir=tmp_path / "artifacts",
        applied_jobs_path=temp_state_db.applied_jobs_path,
        browser_profile_dir=None,
        jitter_min_ms=0,
        jitter_max_ms=0,
        resume_settle_ms=6000,
    )
    assert audit.status == AttemptStatus.DRY_RUN_PASSED
    by_label = {e.field_label: e for e in audit.fields}
    # Dynamic field added at 1500ms was discovered and corrected from OldCity -> Bengaluru
    assert by_label["Full Name"].filled_value == "Aarav Sharma"
    assert by_label["Location"].filled_value == "Bengaluru"
    assert by_label["Location"].was_auto_parsed is True

