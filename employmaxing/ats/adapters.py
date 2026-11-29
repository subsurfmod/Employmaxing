"""
employmaxing/ats/adapters.py - Platform-Specific ATS Adapters with Honest Limitations & Selector Hints.
Licensed under GNU GPL v3.0.
"""

from employmaxing.ats.base import ATSAdapter


class GenericATSAdapter(ATSAdapter):
    ats_type = "generic"
    form_root_selectors = ["form", "main", "body"]
    known_limitations = [
        "Custom multi-step wizard forms require reviewing each step before advancing.",
        "Ambiguous or unlabelled custom fields are intentionally left blank for manual review.",
    ]


class GreenhouseATSAdapter(ATSAdapter):
    ats_type = "greenhouse"
    form_root_selectors = ["#application_form", "#main_fields", "form"]
    known_limitations = [
        "Custom demographic/EEO React-Select comboboxes may require manual confirmation.",
        "reCAPTCHA / email verification codes require human completion before final Submit.",
    ]


class LeverATSAdapter(ATSAdapter):
    ats_type = "lever"
    form_root_selectors = ["#application-form", ".application-form", "form"]
    known_limitations = [
        "hCaptcha challenges on final submission must be completed manually by the candidate.",
    ]


class AshbyATSAdapter(ATSAdapter):
    ats_type = "ashby"
    form_root_selectors = ["form", "[class*='ashby-application']", "main"]
    known_limitations = [
        "Custom button-pill boolean toggles outside standard <input>/<select> controls are surfaced for manual click.",
    ]


class WorkdayATSAdapter(ATSAdapter):
    ats_type = "workday"
    form_root_selectors = ["[data-automation-id='applyFlowPage']", "main", "body"]
    known_limitations = [
        "Workday uses multi-page authenticated flows; candidate sign-in and step transitions remain manual.",
        "Use per-field Quick Copy or Universal Bookmarklet on each visible Workday step.",
    ]


class BambooHRATSAdapter(ATSAdapter):
    ats_type = "bamboohr"
    form_root_selectors = ["form", "main"]
    known_limitations = ["Custom date-picker widgets should be verified visually before submitting."]


class SmartRecruitersATSAdapter(ATSAdapter):
    ats_type = "smartrecruiters"
    form_root_selectors = ["oc-application-form", "form", "main"]
    known_limitations = ["Multi-step account/screening prompts require human review before final submission."]


ADAPTER_MAP: dict[str, type[ATSAdapter]] = {
    "generic": GenericATSAdapter,
    "greenhouse": GreenhouseATSAdapter,
    "lever": LeverATSAdapter,
    "ashby": AshbyATSAdapter,
    "workday": WorkdayATSAdapter,
    "bamboohr": BambooHRATSAdapter,
    "smartrecruiters": SmartRecruitersATSAdapter,
}


def get_ats_adapter(ats_type: str) -> ATSAdapter:
    cls = ADAPTER_MAP.get((ats_type or "").lower(), GenericATSAdapter)
    return cls()
