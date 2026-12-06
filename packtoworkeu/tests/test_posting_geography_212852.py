from types import SimpleNamespace

import pytest

from packtoworkeu.scanning.career.posting_fields import listing_locations, confirmed_place
from packtoworkeu.scanning.career.career_scanner import CareerPortalScanner, _static_next_page_url, sniff_provider
from packtoworkeu.core.location_evidence import observed_geography, row_geography


def test_no_card_cross_contamination():
    base='https://englishjobsearch.at/jobs/Analyst'
    card='<div class="js-job" id="one"><a href="/clickout/one?q=a">Job</a><li><svg><path d="M17.657 16.657l-4.243"/></svg>Vienna</li></div>'
    assert listing_locations(card+card.replace('one','two').replace('M17.657','not-a-pin'),base)=={'https://englishjobsearch.at/clickout/one?q=a':'Vienna'}


def test_randstad_pager_and_province():
    base='https://www.randstad.be/nl/jobs/'
    assert _static_next_page_url('<a href="/werknemers/jobs/page-2/">2</a>',base).endswith('/werknemers/jobs/page-2/')
    assert not _static_next_page_url('<a href="https://other.test/jobs/page-2/">2</a>',base)
    assert confirmed_place('Halle, Vlaams-Brabant')=='Halle, Vlaams-Brabant, Belgium'
    assert confirmed_place('Halle')=='Halle'
    assert observed_geography('Are','','address')==('','')


def test_oracle_job_identity_and_filtered_route():
    url='https://tenant.oraclecloud.com/hcmUI/CandidateExperience/nl/sites/CX_1001/jobs'
    assert sniff_provider('',url)[:2]==('oracle','CX_1001')
    assert sniff_provider('',url+'?keyword=test')[0]!='oracle'
    fake=SimpleNamespace(cancel_event=None,pause_event=None,_http_fetch_with_retry=lambda *_:'{"items":[{"requisitionList":[{"Id":5925,"Title":"Example","PrimaryLocation":"Waterloo","PrimaryLocationCountry":"BE"}]}]}')
    rows,_=CareerPortalScanner._fetch_oracle_jobs(fake,{'careers_url':url})
    assert rows[0]['job_url']==url.removesuffix('/jobs')+'/job/5925' and rows[0]['posting_country_code']=='BE'


# IKEA's TalentBrew feed can publish global jobs with only a city plus a
# subnational label. These countries come from the posting string itself, not
# the "Ikea Italia" seed or its Europe target.
_IKEA_SUBNATIONAL_CASES = [
    ('Bremen-Brinkum, Niedersachsen', 'Germany'),
    ('Orla, Województwo podlaskie', 'Poland'),
    ('München-Eching, Regierungsbezirk Oberbayern, Bayern', 'Germany'),
    ('Chlastawa, Województwo lubuskie', 'Poland'),
    ('München-Brunnthal, Regierungsbezirk Oberbayern, Bayern', 'Germany'),
    ('Dietlikon Dietlikon (Dorf), Kanton Zürich', 'Switzerland'),
    ('Pacé, Bretagne', 'France'),
    ('София, Област София град', 'Bulgaria'),
    ('横浜, 神奈川県', 'Japan'),
    ('長久手市, 愛知県', 'Japan'),
    ('Gentofte Kommune, Region Hovedstaden', 'Denmark'),
    ('Hospitalet de Llobregat, Comunidad Autónoma de Cataluña', 'Spain'),
    ('Großburgwedel, Niedersachsen', 'Germany'),
    ('Godorf, Nordrhein-Westfalen', 'Germany'),
    ('岡本, 神戸, 兵庫県', 'Japan'),
    ('前橋, 群馬県', 'Japan'),
    ('美里', ''),  # ambiguous without a prefecture/country component
    ('糟屋郡, 福岡県', 'Japan'),
    ('大阪市, 大阪府', 'Japan'),
    ('渋谷, 東京都', 'Japan'),
    ('Hanau, Hessen', 'Germany'),
    ('Basel-Pratteln, Kanton Basel-Landschaft', 'Switzerland'),
    ('Warszawa, Województwo mazowieckie', 'Poland'),
    ('Kampong Simparg Ampat Bagan Nakoda Omar', 'Malaysia'),
    ('Jerez de la Frontera, Provincia de Cádiz, Andalucía', 'Spain'),
    ('Fleury-sur-Orne, Normandie', 'France'),
    ('Wallau, Regierungsbezirk Darmstadt, Hesse', 'Germany'),
    ('Nederlands', ''),  # language label alone is not country evidence
    ('Gentofte Kommune, Capital Region', 'Denmark'),
    ('Пловдив, Пловдив', 'Bulgaria'),
    ('Caïdat de Zenata', 'Morocco'),
    ('船橋市, 千葉県', 'Japan'),
    ('立川, 東京都', 'Japan'),
    ('Billingstad, Viken', 'Norway'),
    ('温香镇, 辽宁', 'China'),
    ('Karlstad, Värmlands län', 'Sweden'),
    ('Limoges, Nouvelle-Aquitaine', 'France'),
    ('Almería, Andalucía', 'Spain'),
    ('Vestby, Vestby, Viken', 'Norway'),
    ('Kamen, Nordrhein-Westfalen', 'Germany'),
    ('Bielsko-Biała, Województwo śląskie', 'Poland'),
    ('Al Ain, Abu Dhabi Emirate', 'United Arab Emirates'),
    ('Pamplona, Comunidad Foral de Navarra', 'Spain'),
    ('용인시, 경기도', 'South Korea'),
    ('Goth Busan, 신드 주', 'Pakistan'),
    ('Sligo, Connaught', 'Ireland'),
    ('Бургас, Бургас', 'Bulgaria'),
    ('Springvale, Victoria', 'Australia'),
    ('Morelia, Estado de Michoacán de Ocampo', 'Mexico'),
    ('León, Estado de Guanajuato', 'Mexico'),
    ('Pto Vallarta, Estado de Jalisco', 'Mexico'),
    ('Trnava, Trnavský', 'Slovakia'),
]


@pytest.mark.parametrize('location,expected_country', _IKEA_SUBNATIONAL_CASES)
def test_ikea_subnational_location_country_comes_from_observed_location(location, expected_country):
    assert observed_geography(location, location, 'card') == (location, expected_country)


def test_ikea_unknown_place_does_not_inherit_seed_country():
    row={'Job Location':'美里','Raw Location':'','Location Source':'card',
         'Target Country':'Italy','Seed Name':'Ikea Italia'}
    assert row_geography(row) == ('美里','')
    row['Job Location']='Springvale, Victoria'
    assert row_geography(row) == ('Springvale, Victoria','Australia')
