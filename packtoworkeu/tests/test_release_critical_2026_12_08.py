import json
import pytest
from packtoworkeu.scanning.ats import ats_scanner as ats
from packtoworkeu.scanning.ats.bol_descriptions import sitemap_jobs, posting_description


def test_workday_student_policy_title_is_narrow():
    s = ats.ATSScanner(skip_preflight=True)
    good = 'https://kiongroup.wd3.myworkdayjobs.com/KIONGroup/job/A/Werkstudent-Data-Protection_JR-0099652'
    assert s.valid_title('Werkstudent Data Protection', good)
    assert not s.valid_title('Werkstudent Data Protection', 'https://example.com/job/A/test_123')
    assert not s.valid_title('Werkstudent Privacy Policy', good)
    assert not s.valid_title('Werkstudent Data Protection Policy', good)
    assert not s.valid_title('Werkstudent Data Protection', 'https://kiongroup.wd3.myworkdayjobs.com/search')
    assert not s.valid_title('Werkstudent Talent Community Data Protection', good)


def test_workday_explicit_location_prefix_only():
    s = ats.ATSScanner(skip_preflight=True)
    assert s._workday_structured_location('USA.CA.Home Office Bay Area') == 'United States'
    assert s._workday_structured_location('GBR Virtual worker (CSC location)') == 'United Kingdom'
    assert s._workday_structured_location('IND Prestige Bangalore 2053 (CSC Location)') == 'India'
    assert s._workday_structured_location('PAN - PANAMA CITY') == 'Panama'
    assert s._workday_structured_location('USA - London, United Kingdom') != 'United States'
    assert s._workday_structured_location('USAmazing office') != 'United States'


def test_bol_fallback_requires_matching_identity_and_first_party_sitemap():
    xml = '<urlset><url><loc>https://careers.bol.com/en/jobs/engineer/123/</loc></url><url><loc>https://evil.example/en/jobs/engineer/456/</loc></url></urlset>'
    assert sitemap_jobs(xml) == {'123': 'https://careers.bol.com/en/jobs/engineer/123/'}
    html = '<script type="application/ld+json">' + json.dumps({'@type':'JobPosting','identifier':{'value':'123'},'title':'Engineer','description':'Develop reliable systems.'}) + '</script>'
    assert 'Develop reliable systems' in posting_description(html, '123', 'Engineer')
    assert posting_description(html, '456', 'Engineer') == ''
    assert posting_description(html, '123', 'Manager') == ''
