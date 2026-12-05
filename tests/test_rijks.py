import xml.etree.ElementTree as ET

from app import indexer
from app.sources import rijks

RECORD = """<record xmlns="http://www.openarchives.org/OAI/2.0/">
 <header><identifier>https://id.rijksmuseum.nl/{n}</identifier></header>
 <metadata><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
   xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"
   xmlns:edm="http://www.europeana.eu/schemas/edm/" xmlns:ore="http://www.openarchives.org/ore/terms/"
   xmlns:skos="http://www.w3.org/2004/02/skos/core#">
  <ore:Aggregation>
   <edm:isShownBy rdf:resource="https://iiif.micr.io/abc/full/max/0/default.jpg"/>
   <edm:rights rdf:resource="{rights}"/>
  </ore:Aggregation>
  <edm:ProvidedCHO>
   <dc:title xml:lang="nl">Melkmeisje</dc:title><dc:title xml:lang="en">The Milkmaid</dc:title>
   <dcterms:created xml:lang="en">c. 1660</dcterms:created>
   <dc:type rdf:resource="t"/><dc:creator rdf:resource="a"/>
  </edm:ProvidedCHO>
  <edm:Agent rdf:about="a"><skos:prefLabel xml:lang="en">Johannes Vermeer</skos:prefLabel></edm:Agent>
  <skos:Concept rdf:about="t"><skos:prefLabel xml:lang="en">painting</skos:prefLabel></skos:Concept>
 </rdf:RDF></metadata></record>"""
PD = "http://creativecommons.org/publicdomain/mark/1.0/"


def record(n=1, rights=PD):
    return ET.fromstring(RECORD.format(n=n, rights=rights))


def test_parses_public_domain_records_only():
    work = rijks.parse_record(record())
    assert (work["id"], work["title"], work["artist"], work["type"], work["year"]) == (
        "rijks:1", "The Milkmaid", "Johannes Vermeer", "Painting", 1660)
    assert rijks.parse_record(record(rights="http://rightsstatements.org/vocab/InC/1.0/")) is None


class Reply:
    status_code = 200

    def __init__(self, content=b"", data=None):
        self.content, self.data = content, data

    def json(self):
        return self.data


def test_harvest_follows_pages_and_sizes_each_image():
    def page(n, token):
        body = ET.tostring(record(n)).decode()
        return Reply(f'<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>{body}'
                     f'<resumptionToken>{token}</resumptionToken></ListRecords></OAI-PMH>'.encode())

    class Session:
        def get(self, url, params=None, **kw):
            if url.endswith("info.json"):
                return Reply(data={"width": 7680, "height": 4320})
            if "resumptionToken" in params:
                return page(2, "")
            return page(1, "more")

    session = Session()
    assert rijks.ids(session, ["top", "paintings"]) == ["1", "2"]
    work = rijks.fetch(session, "1")
    assert (work["width"], work["height"], work["boost"]) == (3840, 2160, 2)
    assert indexer.prepare(work)["fit"] == "full"
