"""Visual PNG + interactive HTML/JSON Fill Audit Report generator."""

from __future__ import annotations

import base64
import html
from pathlib import Path

from .models import AttemptAudit, ResolutionTier, RunMode


def _tier_badge_class(tier: ResolutionTier) -> str:
    return {
        ResolutionTier.PROFILE: "tier-profile",
        ResolutionTier.ANSWER_BANK: "tier-bank",
        ResolutionTier.LLM: "tier-llm",
        ResolutionTier.UNFILLED: "tier-unfilled",
    }.get(tier, "tier-unfilled")


def _encode_image_data_uri(screenshot_path: str | None) -> str | None:
    if not screenshot_path:
        return None
    p = Path(screenshot_path)
    if not p.is_file():
        return None
    encoded = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def render_audit_html(audit: AttemptAudit) -> str:
    """Render a self-contained HTML Fill Audit Report for an application attempt."""
    job = audit.job
    img_uri = _encode_image_data_uri(audit.screenshot_path)

    gate_rows = []
    if audit.gate_report is not None:
        for gate in audit.gate_report.gates:
            badge = (
                '<span class="badge pass">PASS</span>'
                if gate.passed
                else '<span class="badge fail">FAIL</span>'
            )
            gate_rows.append(
                f"<tr><td>{html.escape(gate.gate_name)}</td>"
                f"<td>{badge}</td>"
                f"<td>{html.escape(gate.reason)}</td></tr>"
            )
    else:
        gate_rows.append('<tr><td colspan="3">Safety gates not evaluated</td></tr>')

    field_rows = []
    for entry in audit.fields:
        tier_cls = _tier_badge_class(entry.resolution_tier)
        req_badge = '<span class="badge req">REQ</span>' if entry.required else "opt"
        human_badge = (
            '<span class="badge warn">NEEDS HUMAN</span>'
            if entry.needs_human
            else '<span class="badge ok">OK</span>'
        )
        val_display = html.escape(entry.filled_value if entry.filled_value is not None else "")
        field_rows.append(
            f"<tr data-tier='{html.escape(entry.resolution_tier.value)}' data-human='{str(entry.needs_human).lower()}'>"
            f"<td>{entry.step_index}</td>"
            f"<td><strong>{html.escape(entry.field_label)}</strong></td>"
            f"<td><code>{html.escape(entry.field_type.value)}</code></td>"
            f"<td>{req_badge}</td>"
            f"<td class='val-cell'>{val_display or '<em>&lt;empty&gt;</em>'}</td>"
            f"<td><span class='badge {tier_cls}'>{html.escape(entry.resolution_tier.value)}</span></td>"
            f"<td>{entry.confidence:.2f}</td>"
            f"<td>{human_badge}</td>"
            f"<td>{html.escape(entry.reasoning)}</td>"
            f"</tr>"
        )

    screenshot_block = (
        f'<img src="{img_uri}" alt="Application screenshot" class="shot" />'
        if img_uri
        else "<p><em>No screenshot captured.</em></p>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>OpenHire Apply Audit — {html.escape(job.company_name or 'Unknown')} / {html.escape(job.job_title or 'Application')}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px 22px; margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.04); }}
  h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
  h2 {{ margin: 0 0 12px 0; font-size: 16px; color: #1e293b; }}
  .meta {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; font-size: 13px; color: #334155; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
  th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .pass, .ok, .tier-profile {{ background: #dcfce7; color: #166534; }}
  .tier-bank {{ background: #dbeafe; color: #1e40af; }}
  .tier-llm {{ background: #fef9c3; color: #854d0e; }}
  .tier-unfilled, .fail, .warn {{ background: #fee2e2; color: #991b1b; }}
  .req {{ background: #e0e7ff; color: #3730a3; }}
  .toolbar {{ display: flex; gap: 10px; margin-bottom: 10px; align-items: center; }}
  input[type="search"], select {{ padding: 6px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; }}
  .shot {{ max-width: 100%; border: 1px solid #cbd5e1; border-radius: 8px; }}
  .val-cell {{ max-width: 280px; word-break: break-word; }}
</style>
</head>
<body>
  <div class="card">
    <h1>OpenHire Apply — Fill Audit Report</h1>
    <div class="meta">
      <div><strong>Attempt ID:</strong> {audit.attempt_id if audit.attempt_id is not None else 'N/A'}</div>
      <div><strong>Mode:</strong> <code>{html.escape(audit.mode.value)}</code></div>
      <div><strong>Status:</strong> <code>{html.escape(audit.status.value)}</code></div>
      <div><strong>Submit Clicked:</strong> {str(audit.submit_clicked)}</div>
      <div><strong>Company:</strong> {html.escape(job.company_name or 'N/A')}</div>
      <div><strong>Job Title:</strong> {html.escape(job.job_title or 'N/A')}</div>
      <div><strong>ATS Platform:</strong> {html.escape(job.ats_platform)}</div>
      <div><strong>URL:</strong> <a href="{html.escape(job.application_url)}">{html.escape(job.application_url)}</a></div>
    </div>
  </div>

  <div class="card">
    <h2>5 Pre-Flight Safety Gates</h2>
    <table>
      <thead><tr><th>Gate</th><th>Result</th><th>Details</th></tr></thead>
      <tbody>{"".join(gate_rows)}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Field Fill Audit ({len(audit.fields)} fields)</h2>
    <div class="toolbar">
      <input type="search" id="fieldSearch" placeholder="Filter fields..." oninput="filterRows()" />
      <select id="tierFilter" onchange="filterRows()">
        <option value="all">All Tiers</option>
        <option value="profile">profile</option>
        <option value="answer_bank">answer_bank</option>
        <option value="llm">llm</option>
        <option value="unfilled">unfilled</option>
        <option value="needs_human">needs_human only</option>
      </select>
    </div>
    <table id="fieldsTable">
      <thead>
        <tr>
          <th>Step</th><th>Label</th><th>Type</th><th>Req</th>
          <th>Filled Value</th><th>Tier</th><th>Conf</th><th>Review</th><th>Reasoning</th>
        </tr>
      </thead>
      <tbody>{"".join(field_rows)}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Captured Screenshot</h2>
    {screenshot_block}
  </div>

  <script>
    function filterRows() {{
      const q = (document.getElementById("fieldSearch").value || "").toLowerCase();
      const tier = document.getElementById("tierFilter").value;
      const rows = document.querySelectorAll("#fieldsTable tbody tr");
      rows.forEach(tr => {{
        const text = tr.textContent.toLowerCase();
        const rowTier = tr.getAttribute("data-tier");
        const isHuman = tr.getAttribute("data-human") === "true";
        let show = text.includes(q);
        if (tier === "needs_human") show = show && isHuman;
        else if (tier !== "all") show = show && rowTier === tier;
        tr.style.display = show ? "" : "none";
      }});
    }}
  </script>
</body>
</html>
"""


def write_audit_reports(
    audit: AttemptAudit,
    artifacts_dir: str | Path,
) -> tuple[Path, Path]:
    """Write ``{mode}_{attempt_id}.html`` and ``.json`` into ``artifacts_dir``."""
    out_dir = Path(artifacts_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    mode_slug = "dry_run" if audit.mode == RunMode.DRY_RUN else audit.mode.value.replace("-", "_")
    suffix = str(audit.attempt_id) if audit.attempt_id is not None else "preview"
    html_path = out_dir / f"{mode_slug}_{suffix}.html"
    json_path = out_dir / f"{mode_slug}_{suffix}.json"

    audit.audit_html_path = str(html_path)
    audit.audit_json_path = str(json_path)

    json_path.write_text(audit.model_dump_json(indent=2), encoding="utf-8")
    html_path.write_text(render_audit_html(audit), encoding="utf-8")
    return html_path, json_path
