"""Observed job geography, shared by CSV writers and ingestion.

Board/seed/HQ country hints do not become facts merely by being normalized.
No network, locale/HQ inference, or destructive retrospective operation.
"""
from __future__ import annotations

import re
import unicodedata

from packtoworkeu.core.location_country import COUNTRY_NAMES, country_from_location

_HINTS={'site_host','site','seed','seed_url','target_country','company_hq','hq','headquarters'}
_EMPTY={'','unknown','not specified','global','multiple locations'}


def _norm_component(value):
    """Normalize an observed location component without discarding its script."""
    text=unicodedata.normalize('NFKD',str(value or '')).casefold()
    text=''.join(char for char in text if not unicodedata.combining(char))
    return re.sub(r'\s+',' ',re.sub(r'[\W_]+',' ',text,flags=re.UNICODE)).strip()


# A small evidence-layer supplement for explicit first-party subnational
# location tokens that the conservative base gazetteer does not resolve. These
# are exact names/administrative labels, not seed-country or employer-HQ
# fallbacks. The entries cover observed IKEA global-board strings, including
# CJK/Cyrillic/Korean labels; ambiguous location-only "美里" is intentionally
# absent. Keep this layer here rather than changing location_country.py.
_SUBNATIONAL_COUNTRY={
    # Germany
    'niedersachsen':'Germany','bayern':'Germany','bavaria':'Germany',
    'oberbayern':'Germany','regierungsbezirk oberbayern':'Germany',
    'regierungsbezirk darmstadt':'Germany','hessen':'Germany','hesse':'Germany',
    'nordrhein westfalen':'Germany',
    # Poland: voivodeship names are explicit subdivision evidence.
    'podlaskie':'Poland','wojewodztwo podlaskie':'Poland',
    'lubuskie':'Poland','wojewodztwo lubuskie':'Poland',
    'mazowieckie':'Poland','wojewodztwo mazowieckie':'Poland',
    'slaskie':'Poland','wojewodztwo slaskie':'Poland',
    # Switzerland and Denmark.
    'kanton zurich':'Switzerland','zurich canton':'Switzerland',
    'kanton basel landschaft':'Switzerland','basel landschaft':'Switzerland',
    'region hovedstaden':'Denmark','hovedstaden':'Denmark',
    'gentofte kommune':'Denmark','gentofte':'Denmark',
    # Japan: observed prefecture names in Japanese and romanized form.
    '神奈川県':'Japan','kanagawa prefecture':'Japan','kanagawa':'Japan',
    '愛知県':'Japan','aichi prefecture':'Japan','aichi':'Japan',
    '兵庫県':'Japan','hyogo prefecture':'Japan','hyogo':'Japan',
    '群馬県':'Japan','gunma prefecture':'Japan','gunma':'Japan',
    '福岡県':'Japan','fukuoka prefecture':'Japan','fukuoka':'Japan',
    '大阪府':'Japan','osaka prefecture':'Japan','osaka':'Japan',
    '東京都':'Japan','tokyo metropolis':'Japan','tokyo':'Japan',
    '千葉県':'Japan','chiba prefecture':'Japan','chiba':'Japan',
    # France, Spain and Ireland.
    'bretagne':'France','normandie':'France','nouvelle aquitaine':'France',
    'comunidad autonoma de cataluna':'Spain',
    'comunidad foral de navarra':'Spain','andalucia':'Spain',
    'provincia de cadiz':'Spain','connaught':'Ireland',
    # Bulgaria (native-script municipal/provincial names).
    'област софия град':'Bulgaria','софия':'Bulgaria',
    'пловдив':'Bulgaria','бургас':'Bulgaria',
    # Norway, China, the United Arab Emirates, South Korea and Pakistan.
    'viken':'Norway','värmlands län':'Sweden',
    '温香镇':'China','辽宁':'China','辽宁省':'China',
    'liaoning':'China','liaoning province':'China',
    'abu dhabi emirate':'United Arab Emirates','emirate of abu dhabi':'United Arab Emirates',
    'abu dhabi':'United Arab Emirates',
    '경기도':'South Korea','gyeonggi do':'South Korea','gyeonggi do province':'South Korea',
    '신드 주':'Pakistan','sindh':'Pakistan','sindh province':'Pakistan',
    # Australia and Mexico.
    'victoria':'Australia',
    'estado de michoacan de ocampo':'Mexico','michoacan de ocampo':'Mexico',
    'estado de guanajuato':'Mexico','guanajuato':'Mexico',
    'estado de jalisco':'Mexico','jalisco':'Mexico',
    # Slovakia, Morocco and the observed Malaysian settlement spelling.
    'trnavsky':'Slovakia','trnavsky kraj':'Slovakia',
    'caidat de zenata':'Morocco',
    'kampong simparg ampat bagan nakoda omar':'Malaysia',
    'kampong simpang ampat bagan nakhoda omar':'Malaysia',
    'kampung simpang ampat bagan nakhoda omar':'Malaysia',
}
# Normalize every key with the same Unicode rule used for incoming text (notably
# NFKD's decomposition of Hangul syllables into jamo).
_SUBNATIONAL_COUNTRY={_norm_component(name):country
                      for name,country in _SUBNATIONAL_COUNTRY.items()}

# Full country-name aliases are used only to protect an explicit country in the
# location string from a conflicting subdivision token (e.g. a U.S. state
# named Georgia). Ambiguous one-word names are left to country_from_location.
_AMBIGUOUS_COUNTRY_NAMES={
    'georgia','jordan','turkey','niger','chad','mali','togo','guinea','gambia',
    'cameroon','bahamas','samoa','palau','tuvalu','niue','guam',
}
_COUNTRY_BY_NORMALIZED_NAME={
    _norm_component(name):country
    for name,country in COUNTRY_NAMES.items()
    if _norm_component(name) and _norm_component(name) not in _AMBIGUOUS_COUNTRY_NAMES
}


def _location_components(location):
    return [part.strip() for part in re.split(
        r"[,;|/()\[\]]+|\s+[-–—]\s+",str(location or "")) if part.strip()]


def _explicit_country_name(location):
    for part in reversed(_location_components(location)):
        country=_COUNTRY_BY_NORMALIZED_NAME.get(_norm_component(part),'')
        if country:
            return country
    return ''


def _subnational_country(location):
    parts=_location_components(location)
    # The word "Victoria" is shared by Australian, Canadian and other places.
    # Its observed IKEA form has a separate locality before the state name;
    # do not turn a bare "Victoria" into Australia.
    for part in reversed(parts):
        name=_norm_component(part)
        if name=='victoria' and len(parts)<2:
            continue
        country=_SUBNATIONAL_COUNTRY.get(name,'')
        if country:
            return country
    return ''


def _observed_country(location):
    """Resolve explicit country, then explicit subdivision, then the base map."""
    explicit=_explicit_country_name(location)
    if explicit:
        return explicit
    subnational=_subnational_country(location)
    if subnational:
        return subnational
    return country_from_location(location) or ''


def is_location_hint(source):
    parts=set(str(source or '').strip().casefold().replace('-','_').split('+'))
    return bool(parts&_HINTS)


def observed_geography(location='',raw_location='',source=''):
    source=str(source or '').strip().casefold()
    loc=str(location or '').strip();raw=str(raw_location or '').strip()
    if loc.casefold() in _EMPTY or (source=='address' and loc=='Are' and not raw):loc=''
    if raw.casefold()in _EMPTY:raw=''
    if is_location_hint(source):
        # An original card/field string can contain actual geography even when
        # normalization subsequently appended a guessed host country.
        if source not in {'company_hq','hq','headquarters','seed','target_country'} and raw:
            loc=raw
        elif '+site' in source and ',' in loc:
            loc=loc.rsplit(',',1)[0].strip()
        else:loc=''
    country=_observed_country(loc) if loc else ''
    if not country and raw and raw!=loc and source not in ('', 'none') and not is_location_hint(source):
        country=_observed_country(raw)
    return loc,str(country or '')


def row_geography(row):
    return observed_geography(row.get('Job Location',''),row.get('Raw Location',''),row.get('Location Source',''))


def apply_row_geography(row):
    """Normalize one fresh scan observation; keep valid seed_url jobs accepted."""
    old_source=row.get('Location Source','');old=row.get('Job Location','')
    loc,country=row_geography(row)
    if is_location_hint(old_source):
        row['_location_hint']=str(old or '')
        row['_location_hint_source']=str(old_source or '')
        row['Location Source']='card' if loc and row.get('Raw Location') else ('observed_place' if loc else 'none')
        row['Location Confidence']='medium' if loc else 'none'
        if str(row.get('Scope Policy') or '').casefold()=='seed_url':
            target=str(row.get('Target Country') or '').strip()
            if not country or (target and target.casefold()not in ('global',country.casefold())):
                row['Scope Confidence']='unverified_seed_url'
    row['Job Location']=loc or 'Unknown'
    row['Job Country']=country or 'Unknown'
    return row


def detail_location(existing, incoming, country='', source=''):
    """Country-only JD metadata must not erase a compatible observed place.

    Preserve only geography already supported by this posting, never seed/HQ
    hints or conflicting/ambiguous countries. A more specific JD place wins.
    """
    from packtoworkeu.core.place_index import explicit_country_name
    observed,observed_country=observed_geography(existing,source=source)
    incoming=str(incoming or '').strip()
    if (incoming and country and observed and observed_country==country
            and explicit_country_name(incoming,allow_code=True)==country):
        return observed
    return incoming
