import requests
from bs4 import BeautifulSoup
import re
import os
from typing import Dict, List, Optional, Tuple
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse, quote_plus
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
try:
    from firecrawl import FirecrawlApp
except Exception:
    FirecrawlApp = None

logger = logging.getLogger(__name__)
load_dotenv()

COURSE_SYNONYMS = {
    "ITEC 1101": ["computer science", "information systems", "intro to computing"],
    "ENGL 1101": ["english literature", "literary analysis", "Writing"],
    "HIST 2110": ["history", "world history", "historical events"],
}

SUBJECT_SYNONYMS = {
    "ENGL": ["english", "composition", "writing", "rhetoric", "literature"],
    "HIST": ["history", "historical", "world history", "us history"],
    "BIOL": ["biology", "life science", "intro biology"],
    "ITEC": ["information technology", "computing", "computer applications"],
    "ARTS": ["arts", "visual arts", "creative arts"],
    "MATH": ["mathematics", "math", "calculus", "algebra"],
    "PHYS": ["physics", "physical science", "intro physics"],
    "CHEM": ["chemistry", "chemical science", "intro to chemistry"],
}

STOP_WORDS = {
    "and", "or", "the", "for", "of", "to", "in", "a", "an", "with", "course"
}

class ALGScraper:
    def __init__(self, base_url='https://alg.manifoldapp.org/'):
        self.base_url = base_url
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0'
        })
        retry_strategy = Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount('http://', adapter)
        self.session.mount('https://', adapter)
        self.query_cache: Dict[str, List[Dict]] = {}
        self.detail_cache: Dict[str, Dict] = {}
        self.max_results = 30
        self.firecrawl_limit = 10
        self.firecrawl_app = self._init_firecrawl_client()

    def _init_firecrawl_client(self):
        """Initialize Firecrawl only when key and client are available."""
        api_key = os.getenv('FIRECRAWL_API_KEY', '').strip()
        if not api_key:
            return None
        if FirecrawlApp is None:
            logger.warning("FIRECRAWL_API_KEY is set but firecrawl client is unavailable")
            return None

        try:
            return FirecrawlApp(api_key=api_key)
        except Exception as e:
            logger.warning(f"Failed to initialize Firecrawl client: {e}")
            return None

    # ----------------------------
    # QUERY EXPANSION
    # ----------------------------
    def expand_query(self, query: str, course_code: str = None) -> List[str]:
        queries = [query.strip()]
        subject, number = self._parse_course_code(course_code)

        if subject:
            queries.extend(self._rewrite_subject_in_query(query, subject))

        if course_code and course_code in COURSE_SYNONYMS:
            queries.extend(COURSE_SYNONYMS[course_code])

        if subject:
            queries.extend(SUBJECT_SYNONYMS.get(subject, []))

        if subject and number:
            # Expand the same course code into common variants.
            queries.extend([
                f"{subject} {number}",
                f"{subject}{number}",
                f"{subject}-{number}",
                f"{subject.lower()} {number}",
                f"{subject} {number} open educational resources",
                f"{subject} {number} open textbook",
            ])

            for synonym in SUBJECT_SYNONYMS.get(subject, []):
                queries.extend([
                    f"{synonym} {number}",
                    f"{synonym} open textbook",
                    f"{synonym} oer",
                ])

        keywords = self._extract_keywords(query)
        queries.extend(keywords)
        queries.extend([f"{k} open textbook" for k in keywords[:4]])

        if subject:
            queries.extend([
                subject,
                f"{subject} open textbook",
                f"{subject} oer",
            ])

        if number:
            queries.extend([
                number,
                f"course {number}",
            ])

        # Preserve order while deduplicating and dropping very short terms.
        seen = set()
        deduped = []
        for q in queries:
            normalized = " ".join((q or "").split()).strip().lower()
            if len(normalized) < 3:
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            deduped.append(" ".join((q or "").split()).strip())

        return deduped

    def _rewrite_subject_in_query(self, query: str, subject: str) -> List[str]:
        """
        Replace a subject code in the query with each configured synonym.

        Example: "ENGL 1101 writing" -> "english 1101 writing".
        """
        variants = []
        synonyms = SUBJECT_SYNONYMS.get(subject, [])
        if not query or not synonyms:
            return variants

        subject_pattern = re.compile(rf"\b{re.escape(subject)}\b", re.IGNORECASE)

        for synonym in synonyms:
            rewritten = subject_pattern.sub(synonym, query)
            rewritten = " ".join(rewritten.split()).strip()
            if rewritten and rewritten.lower() != query.strip().lower():
                variants.append(rewritten)

        return variants

    def _parse_course_code(self, course_code: str = None) -> Tuple[str, str]:
        if not course_code:
            return "", ""

        match = re.match(r"^\s*([A-Za-z]{3,5})\s*[- ]?([0-9]{4}[A-Za-z]?)\s*$", course_code)
        if not match:
            return "", ""

        return match.group(1).upper(), match.group(2).upper()

    def _extract_keywords(self, text: str) -> List[str]:
        tokens = re.findall(r"[A-Za-z][A-Za-z0-9'-]+", (text or "").lower())
        filtered = [t for t in tokens if len(t) > 3 and t not in STOP_WORDS]
        return filtered[:8]

    # ----------------------------
    # MAIN SEARCH PIPELINE
    # ----------------------------
    def search_resources(self, query: str, course_code: str = None) -> List[Dict]:
        queries = self.expand_query(query, course_code)

        all_results = []
        for q in queries:
            results = self._search_with_pagination(q, max_pages=6)
            all_results.extend(results)

        deduped = self._deduplicate(all_results)

        for r in deduped:
            r['score'] = self.score_resource(r, queries, course_code)

        # Preserve the unique set even when the scores are weak.
        # Falling back to raw results would reintroduce duplicates.
        deduped = [r for r in deduped if r.get('score', 0) >= 0]

        ranked = sorted(deduped, key=lambda x: x['score'], reverse=True)

        # Fetch details for a larger top set to increase useful output.
        top_results = ranked[: self.max_results]
        enriched = self._enrich_with_details(top_results)

        # Re-score with full text
        for r in enriched:
            r['score'] += self.score_full_text(r, queries, course_code)

        final_ranked = sorted(enriched, key=lambda x: x['score'], reverse=True)

        return final_ranked[: self.max_results]

    # ----------------------------
    # SINGLE SEARCH
    # ----------------------------
    def _search_with_pagination(self, query: str, max_pages: int = 3) -> List[Dict]:
        cache_key = query.strip().lower()
        cached = self.query_cache.get(cache_key)
        if cached is not None:
            return cached

        all_results = self._search_with_firecrawl(query)
        seen_urls = set()
        for r in all_results:
            canonical = self._canonicalize_url(r.get('url', ''))
            if canonical:
                seen_urls.add(canonical)

        for page in range(1, max_pages + 1):
            page_results = self._search_single(query, page=page)
            if not page_results:
                break

            new_count = 0
            for r in page_results:
                canonical = self._canonicalize_url(r.get('url', ''))
                if canonical and canonical in seen_urls:
                    continue
                if canonical:
                    seen_urls.add(canonical)
                all_results.append(r)
                new_count += 1

            if new_count == 0:
                break

        self.query_cache[cache_key] = all_results
        return all_results

    def _search_with_firecrawl(self, query: str) -> List[Dict]:
        """Use Firecrawl search to discover resource URLs before HTML scraping."""
        if not self.firecrawl_app:
            return []

        try:
            result = self.firecrawl_app.search(
                query=query,
                limit=self.firecrawl_limit,
                scrape_options={'formats': ['markdown']}
            )

            data = []
            if isinstance(result, dict):
                data = result.get('data', [])
            elif hasattr(result, 'get'):
                data = result.get('data', [])
            elif hasattr(result, 'data'):
                data = getattr(result, 'data', [])

            resources = []
            for item in data or []:
                if not isinstance(item, dict):
                    continue

                url = (
                    item.get('url')
                    or item.get('sourceURL')
                    or item.get('sourceUrl')
                    or item.get('source')
                    or ''
                )
                title = item.get('title') or item.get('metadata', {}).get('title') or url
                description = item.get('description') or item.get('markdown') or ''
                if description:
                    description = re.sub(r'\s+', ' ', description).strip()[:600]

                if not url:
                    continue

                resource = {
                    'title': title,
                    'url': url,
                    'description': description,
                    'tags': [],
                    'license': '',
                    'published_date': '',
                    'source': 'firecrawl',
                    'query': query,
                }
                if self._is_valid_resource(resource):
                    resources.append(resource)

            if resources:
                logger.info(f"Firecrawl found {len(resources)} results for query '{query}'")

            return resources

        except Exception as e:
            logger.warning(f"Firecrawl search failed for '{query}': {e}")
            return []

    def _search_single(self, query: str, page: int = 1) -> List[Dict]:
        try:
            url = f"{self.base_url}/search"
            response = self.session.get(url, params={'q': query, 'page': page}, timeout=10)
            response.raise_for_status()

            soup = BeautifulSoup(response.text, 'html.parser')

            resources = []
            items = soup.find_all(['article', 'div'], class_=re.compile(r'project|book|resource', re.I))

            for item in items:
                r = self._extract_resource_info(item, query)
                if r and self._is_valid_resource(r):
                    resources.append(r)

            links = soup.find_all('a', href=re.compile(r'/projects/|/books/', re.I))
            for link in links[:30]:
                r = self._extract_from_link(link, query)
                if r and self._is_valid_resource(r):
                    resources.append(r)

            # Fallback: scrape likely result links even when card markup changes.
            broad_links = soup.find_all('a', href=True)
            for link in broad_links[:120]:
                href = link.get('href', '')
                if not re.search(r'/projects/|/books/|/resource|/textbook', href, re.I):
                    continue
                r = self._extract_from_link(link, query)
                if r and self._is_valid_resource(r):
                    resources.append(r)

            # Additional fallback endpoint pattern for some manifold deployments.
            api_url = f"{self.base_url}/api/search?query={quote_plus(query)}&page={page}"
            try:
                api_response = self.session.get(api_url, timeout=10)
                if api_response.status_code == 200:
                    api_data = api_response.json()
                    if isinstance(api_data, dict):
                        api_items = api_data.get('results', []) or api_data.get('data', [])
                    elif isinstance(api_data, list):
                        api_items = api_data
                    else:
                        api_items = []

                    for item in api_items:
                        if not isinstance(item, dict):
                            continue
                        title = item.get('title') or item.get('name') or ''
                        href = item.get('url') or item.get('path') or item.get('link') or ''
                        if href and not str(href).startswith('http'):
                            href = self.base_url + str(href)
                        resource = {
                            'title': title,
                            'url': href,
                            'description': item.get('description', item.get('summary', '')),
                            'tags': item.get('tags', []) if isinstance(item.get('tags', []), list) else [],
                            'license': item.get('license', ''),
                            'published_date': item.get('published_date', ''),
                            'source': self.base_url,
                            'query': query,
                        }
                        if self._is_valid_resource(resource):
                            resources.append(resource)
            except Exception:
                pass

            return resources

        except Exception as e:
            logger.error(f"Search failed for {query}: {e}")
            return []

    # ----------------------------
    # EXTRACTION
    # ----------------------------
    def _extract_resource_info(self, element, query: str) -> Optional[Dict]:
        try:
            title_elem = element.find(['h1','h2','h3','h4']) or element.find('a')
            title = title_elem.get_text(strip=True) if title_elem else ''

            if not title:
                return None

            link_elem = element.find('a', href=True)
            link = link_elem['href'] if link_elem else ''

            if link and not link.startswith('http'):
                link = self.base_url + link

            desc_elem = element.find('p')
            description = desc_elem.get_text(strip=True) if desc_elem else ''

            return {
                'title': title,
                'url': link,
                'description': description,
                'tags': [],
                'license': '',
                'published_date': '',
                'source': self.base_url,
                'query': query
            }
        except:
            return None

    def _extract_from_link(self, link_elem, query: str) -> Optional[Dict]:
        try:
            title = link_elem.get_text(strip=True)
            href = link_elem.get('href', '')

            if not title or not href:
                return None

            if not href.startswith('http'):
                href = self.base_url + href

            return {
                'title': title,
                'url': href,
                'description': '',
                'tags': [],
                'license': '',
                'published_date': '',
                'source': self.base_url,
                'query': query
            }
        except:
            return None

    # ----------------------------
    # FILTERING
    # ----------------------------
    def _is_valid_resource(self, resource: Dict) -> bool:
        title = resource.get('title', '').lower()
        blacklist = ['home', 'search', 'browse', 'catalog', 'filter', 'sort']

        # Ignore obvious navigation-only pages, but keep broad resource listings.
        if any(word in title for word in blacklist) and len(title) < 25:
            return False

        if len(title) < 3:
            return False

        return True

    def _deduplicate(self, resources: List[Dict]) -> List[Dict]:
        seen = set()
        unique = []

        for r in resources:
            url = self._canonicalize_url(r.get('url', ''))
            title_key = self._normalize_title(r.get('title', ''))
            dedupe_key = url or title_key

            if not dedupe_key:
                continue

            if dedupe_key in seen:
                continue

            seen.add(dedupe_key)
            if url:
                r['url'] = url
            unique.append(r)

        return unique

    def _canonicalize_url(self, url: str) -> str:
        if not url:
            return ""

        parsed = urlparse(url)
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                 if not k.lower().startswith('utm_')]
        normalized = parsed._replace(
            netloc=parsed.netloc.lower(),
            path=parsed.path.rstrip('/'),
            query=urlencode(query)
        )
        return urlunparse(normalized)

    def _normalize_title(self, title: str) -> str:
        clean = re.sub(r'[^a-z0-9 ]+', ' ', (title or '').lower())
        clean = re.sub(r'\s+', ' ', clean).strip()
        return clean

    # ----------------------------
    # SCORING
    # ----------------------------
    def score_resource(self, resource: Dict, terms: List[str], course_code: str = None) -> float:
        score = 0.0
        text = (resource.get('title','') + " " + resource.get('description','')).lower()
        title = resource.get('title', '').lower()
        subject, number = self._parse_course_code(course_code)

        for term in terms:
            term_lower = term.lower()
            if term_lower in text:
                score += 1.5
            if term_lower in title:
                score += 4.0

        if subject and subject.lower() in text:
            score += 2.0
        if number and number.lower() in text:
            score += 2.0
        if subject and number and f"{subject.lower()} {number.lower()}" in title:
            score += 6.0

        # Penalize generic listing/navigation pages.
        generic_terms = ['search', 'browse', 'catalog', 'all resources', 'collections']
        if any(g in title for g in generic_terms):
            score -= 4.0

        if resource.get('license'):
            score += 1.0

        if resource.get('published_date'):
            score += 0.5

        return score

    def score_full_text(self, resource: Dict, terms: List[str], course_code: str = None) -> float:
        score = 0.0
        text = resource.get('full_text','').lower()
        subject, number = self._parse_course_code(course_code)

        for term in terms:
            if term.lower() in text:
                score += 1.0

        if subject and subject.lower() in text:
            score += 1.0
        if number and number.lower() in text:
            score += 1.0

        return score

    # ----------------------------
    # DETAIL ENRICHMENT (ASYNC)
    # ----------------------------
    def _enrich_with_details(self, resources: List[Dict]) -> List[Dict]:
        def fetch(r):
            details = self.get_resource_details(r['url'])
            if details:
                r['full_text'] = details.get('full_text','')
            return r

        enriched = []
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(fetch, r) for r in resources]
            for future in as_completed(futures):
                enriched.append(future.result())

        return enriched

    # ----------------------------
    # DETAIL SCRAPER
    # ----------------------------
    def get_resource_details(self, url: str) -> Optional[Dict]:
        canonical_url = self._canonicalize_url(url)
        cached = self.detail_cache.get(canonical_url)
        if cached is not None:
            return cached

        try:
            response = self.session.get(url, timeout=10)
            response.raise_for_status()

            soup = BeautifulSoup(response.text, 'html.parser')

            main = soup.find('main') or soup.find('article') or soup.find('body')
            text = ''

            if main:
                for tag in main(['script','style']):
                    tag.decompose()

                text = main.get_text(separator=' ', strip=True)[:5000]

            # Pull license/date/tags from common metadata and visible text patterns.
            license_text = ''
            license_meta = soup.find('meta', attrs={'name': re.compile(r'license', re.I)})
            if license_meta:
                license_text = license_meta.get('content', '')
            if not license_text:
                page_text = soup.get_text(' ', strip=True)
                license_match = re.search(r'(CC\s*BY(?:-[A-Z]+)?|Creative\s+Commons|Public\s+Domain)', page_text, re.I)
                if license_match:
                    license_text = license_match.group(1)

            published_date = ''
            date_meta = (
                soup.find('meta', attrs={'property': 'article:published_time'})
                or soup.find('meta', attrs={'name': 'date'})
                or soup.find('time')
            )
            if date_meta:
                published_date = date_meta.get('content', '') if date_meta.name == 'meta' else date_meta.get_text(strip=True)

            tags = []
            keywords_meta = soup.find('meta', attrs={'name': 'keywords'})
            if keywords_meta and keywords_meta.get('content'):
                tags = [t.strip() for t in keywords_meta['content'].split(',') if t.strip()][:10]

            details = {
                'full_text': text,
                'license': license_text,
                'published_date': published_date,
                'tags': tags,
            }
            self.detail_cache[canonical_url] = details
            return details

        except Exception as e:
            logger.error(f"Detail fetch failed: {e}")
            return None


# ----------------------------
# OPTIONAL LLM HOOK (EXTENSION POINT)
# ----------------------------

def llm_filter(resources: List[Dict], course_description: str):
    """
    Placeholder for LLM-based semantic filtering.
    Integrate OpenAI or other LLM here.
    """
    return resources
