"""
Web scraper for GGC Simple Syllabus
Scrapes syllabi information from ggc.simplesyllabus.com

Note: Simple Syllabus is an Angular SPA (Single Page Application), so it requires
JavaScript rendering. This scraper attempts multiple methods.
"""
import requests
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup
import re
import os
from typing import Any, Dict, List, Optional, Tuple
import logging
import json
from urllib.parse import urlparse, urlunparse
from dotenv import load_dotenv
try:
    from firecrawl import FirecrawlApp
except Exception:
    FirecrawlApp = None

logger = logging.getLogger(__name__)
load_dotenv()

class SyllabusScraper:
    """Scraper for GGC Simple Syllabus"""
    
    def __init__(self, base_url='https://ggc.simplesyllabus.com'):
        self.base_url = base_url
        self.max_results = 25
        self.firecrawl_limit = 12
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9'
        })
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

    def _parse_course_code(self, course_code: str) -> Tuple[str, str, str]:
        """Return normalized subject/number and canonical code."""
        if not course_code:
            return '', '', ''

        match = re.match(r"^\s*([A-Za-z]{3,5})\s*[- ]?([0-9]{4}[A-Za-z]?)\s*$", course_code)
        if not match:
            return '', '', ''

        subject = match.group(1).upper()
        number = match.group(2).upper()
        return subject, number, f"{subject} {number}"

    def _course_patterns(self, subject: str, number: str) -> List[re.Pattern]:
        if not subject or not number:
            return []

        patterns = [
            rf"\b{re.escape(subject)}\s*[- ]?{re.escape(number)}\b",
            rf"\b{re.escape(subject.lower())}\s*[- ]?{re.escape(number.lower())}\b",
        ]
        return [re.compile(p, re.IGNORECASE) for p in patterns]

    def _matches_course(self, text: str, subject: str, number: str) -> bool:
        if not subject or not number:
            return False

        for pattern in self._course_patterns(subject, number):
            if pattern.search(text or ''):
                return True
        return False

    def _matches_term(self, text: str, term: Optional[str]) -> bool:
        if not term:
            return True
        term_clean = ' '.join(term.split()).lower()
        return term_clean in (text or '').lower()

    def _normalize_url(self, url: str) -> str:
        if not url:
            return ''
        parsed = urlparse(url)
        normalized = parsed._replace(netloc=parsed.netloc.lower(), fragment='')
        path = normalized.path.rstrip('/') or '/'
        normalized = normalized._replace(path=path)
        return urlunparse(normalized)

    def _dedupe_and_rank(self, syllabi: List[Dict], subject: str, number: str, term: Optional[str]) -> List[Dict]:
        unique = {}
        for item in syllabi:
            title = item.get('title', '')
            description = item.get('description', '')
            instructor = item.get('instructor', '')
            url = self._normalize_url(item.get('url', ''))
            haystack = f"{title} {description} {instructor} {url}"

            if not self._matches_course(haystack, subject, number):
                continue
            if not self._matches_term(haystack, term):
                continue

            score = 0
            if self._matches_course(title, subject, number):
                score += 6
            if self._matches_course(description, subject, number):
                score += 2
            if term and self._matches_term(title + ' ' + description, term):
                score += 2
            if url:
                score += 1

            key = url or re.sub(r'\s+', ' ', title.strip().lower())
            if not key:
                continue

            candidate = {**item, 'url': url or item.get('url', ''), 'match_score': score}
            previous = unique.get(key)
            if not previous or candidate['match_score'] > previous.get('match_score', -1):
                unique[key] = candidate

        ranked = sorted(unique.values(), key=lambda x: x.get('match_score', 0), reverse=True)
        for item in ranked:
            item.pop('match_score', None)
        return ranked

    def _dedupe_relaxed(self, syllabi: List[Dict], term: Optional[str]) -> List[Dict]:
        """Fallback dedupe/ranking that preserves broad matches when strict parsing fails."""
        unique = {}
        for item in syllabi:
            title = item.get('title', '')
            description = item.get('description', '')
            instructor = item.get('instructor', '')
            url = self._normalize_url(item.get('url', ''))
            haystack = f"{title} {description} {instructor} {url}"

            if term and not self._matches_term(haystack, term):
                continue

            score = 0
            if term and self._matches_term(title + ' ' + description, term):
                score += 2
            if url:
                score += 1
            if title:
                score += 1

            key = url or re.sub(r'\s+', ' ', title.strip().lower())
            if not key:
                continue

            candidate = {**item, 'url': url or item.get('url', ''), 'match_score': score}
            previous = unique.get(key)
            if not previous or candidate['match_score'] > previous.get('match_score', -1):
                unique[key] = candidate

        ranked = sorted(unique.values(), key=lambda x: x.get('match_score', 0), reverse=True)
        for item in ranked:
            item.pop('match_score', None)
        return ranked
    
    def search_course(self, course_code: str, term: str = None) -> List[Dict]:
        """
        Search for syllabi by course code
        
        Args:
            course_code: Course code (e.g., 'ENGL 1101')
            term: Term to search (e.g., 'Fall 2025', 'Spring 2026')
        
        Returns:
            List of syllabus information dictionaries
        """
        try:
            subject, number, canonical_course = self._parse_course_code(course_code)
            if not canonical_course:
                logger.error(f"Invalid course code format: {course_code}")
                return []

            # Collect from every strategy, then filter/rank globally.
            all_syllabi: List[Dict] = []
            all_syllabi.extend(self._try_firecrawl_search(canonical_course, term))
            all_syllabi.extend(self._try_direct_search(subject, number, term))
            all_syllabi.extend(self._try_api_search(subject, number, term))
            all_syllabi.extend(self._try_browse_search(canonical_course, term))
            all_syllabi.extend(self._try_playwright_search(canonical_course, term))

            ranked_syllabi = self._dedupe_and_rank(all_syllabi, subject, number, term)
            if ranked_syllabi:
                return ranked_syllabi[: self.max_results]

            # Relaxed fallback keeps broad candidates if strict matching returned none.
            relaxed = self._dedupe_relaxed(all_syllabi, term)
            if relaxed:
                return relaxed[: self.max_results]
            
            # If all methods fail, return basic info
            logger.warning(f"Could not scrape syllabus for {course_code}. Site may require JavaScript rendering.")
            return [{
                'course_code': canonical_course,
                'title': f'{canonical_course} - Course Syllabus',
                'description': f'Syllabus information for {canonical_course}. Note: Website requires JavaScript rendering.',
                'url': self.base_url,
                'instructor': '',
                'source': 'GGC Simple Syllabus (requires manual access)',
                'note': 'This site uses Angular/JavaScript. Playwright rendering may still require interactive login or anti-bot allowances.'
            }]
            
        except Exception as e:
            logger.error(f"Unexpected error in syllabus scraper: {e}")
            return []

    def _try_firecrawl_search(self, course_code: str, term: Optional[str] = None) -> List[Dict]:
        """Use Firecrawl search to discover syllabus pages from the configured URL."""
        if not self.firecrawl_app:
            return []

        subject, number, canonical = self._parse_course_code(course_code)
        if not canonical:
            return []

        term_fragment = f" {term}" if term else ""
        query = (
            f"site:{urlparse(self.base_url).netloc} {canonical} syllabus"
            f"{term_fragment}"
        )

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

            syllabi: List[Dict] = []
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
                if not url:
                    continue

                parsed = urlparse(url)
                if parsed.netloc and parsed.netloc.lower() != urlparse(self.base_url).netloc.lower():
                    continue

                metadata = item.get('metadata', {}) if isinstance(item.get('metadata', {}), dict) else {}
                title = item.get('title') or metadata.get('title') or canonical
                description = item.get('description') or item.get('markdown') or ''
                if description:
                    description = re.sub(r'\s+', ' ', description).strip()[:600]

                syllabi.append({
                    'course_code': canonical,
                    'title': title,
                    'url': self._normalize_url(url),
                    'description': description,
                    'instructor': '',
                    'source': 'GGC Simple Syllabus (Firecrawl)'
                })

            if syllabi:
                logger.info(f"Firecrawl found {len(syllabi)} syllabus candidates for {canonical}")
                return syllabi

            # Fallback: scrape the syllabus library URL directly when search index has no hits.
            library_url = f"{self.base_url}/en-US/syllabus-library"
            scraped = self._try_firecrawl_scrape_library(library_url, canonical)
            if scraped:
                return [scraped]

            return []
        except Exception as e:
            logger.debug(f"Firecrawl search failed: {e}")
            # Best effort fallback to direct page scrape even if search endpoint errors.
            library_url = f"{self.base_url}/en-US/syllabus-library"
            scraped = self._try_firecrawl_scrape_library(library_url, canonical)
            if scraped:
                return [scraped]
            return []

    def _try_firecrawl_scrape_library(self, library_url: str, canonical_course: str) -> Optional[Dict]:
        """Scrape syllabus library page via Firecrawl and return a course-scoped candidate."""
        try:
            document = self.firecrawl_app.scrape(
                library_url,
                formats=['markdown'],
                wait_for=3000
            )
            markdown = ''
            if isinstance(document, dict):
                markdown = document.get('markdown', '')
            elif hasattr(document, 'get'):
                markdown = document.get('markdown', '')
            elif hasattr(document, 'markdown'):
                markdown = getattr(document, 'markdown', '')

            cleaned = re.sub(r'\s+', ' ', markdown or '').strip()
            if not cleaned:
                return None

            return {
                'course_code': canonical_course,
                'title': f'{canonical_course} - Syllabus Library',
                'url': self._normalize_url(library_url),
                'description': cleaned[:700],
                'instructor': '',
                'source': 'GGC Simple Syllabus (Firecrawl)'
            }
        except Exception as e:
            logger.debug(f"Firecrawl scrape fallback failed: {e}")
            return None
    
    def _try_direct_search(self, subject: str, number: str, term: str = None) -> List[Dict]:
        """Try direct URL search"""
        syllabi: List[Dict] = []
        course_code = f"{subject} {number}"
        try:
            # Try actual Simple Syllabus URL structure
            # Based on: https://ggc.simplesyllabus.com/en-US/syllabus-library?organization_id=...
            search_patterns = [
                f"{self.base_url}/en-US/syllabus-library?q={subject}+{number}",
                f"{self.base_url}/en-US/syllabus-library?q={subject}{number}",
                f"{self.base_url}/en-US/syllabus-library?subject={subject}&number={number}",
                f"{self.base_url}/en-US/syllabus-library?search={subject}+{number}",
                f"{self.base_url}/en-US/syllabus-library?course={subject}+{number}",
                f"{self.base_url}/en-US/syllabus-library?query={subject}+{number}",
                f"{self.base_url}/en-US/syllabus-library?keyword={subject}+{number}",
                f"{self.base_url}/search?q={subject}+{number}",
                f"{self.base_url}/search?subject={subject}&number={number}",
                f"{self.base_url}/courses/{subject}/{number}",
                f"{self.base_url}/syllabus/{subject}/{number}",
            ]
            
            for url in search_patterns:
                try:
                    response = self.session.get(url, timeout=10)
                    if response.status_code == 200:
                        soup = BeautifulSoup(response.text, 'html.parser')
                        syllabi.extend(self._extract_from_angular_page(soup, course_code))

                        for script in soup.find_all('script', type='application/json'):
                            try:
                                data = json.loads(script.string or '')
                                syllabi.extend(self._extract_from_json_data(data, course_code))
                            except Exception:
                                continue

                        fallback = self._extract_from_page_content(soup, course_code)
                        if fallback:
                            syllabi.append(fallback)
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"Direct search failed: {e}")
        return syllabi
    
    def _try_api_search(self, subject: str, number: str, term: str = None) -> List[Dict]:
        """Try API endpoints (common in Angular apps)"""
        syllabi: List[Dict] = []
        try:
            # Try API endpoints that Angular apps often use
            api_patterns = [
                f"{self.base_url}/api/v1/syllabi?subject={subject}&number={number}",
                f"{self.base_url}/api/v1/search?q={subject}+{number}",
                f"{self.base_url}/api/syllabi?subject={subject}&number={number}",
                f"{self.base_url}/api/search?q={subject}+{number}",
                f"{self.base_url}/api/courses/{subject}/{number}",
                f"{self.base_url}/api/v2/syllabi?subject={subject}&number={number}",
                f"{self.base_url}/api/v2/search?q={subject}+{number}",
                f"{self.base_url}/en-US/api/syllabi?subject={subject}&number={number}",
                f"{self.base_url}/en-US/api/syllabus-library?q={subject}+{number}",
            ]
            
            for url in api_patterns:
                try:
                    response = self.session.get(url, timeout=10)
                    if response.status_code == 200:
                        try:
                            data = response.json()
                            parsed = self._parse_api_response(data, f"{subject} {number}")
                            syllabi.extend(parsed)
                        except Exception:
                            pass
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"API search failed: {e}")
        return syllabi
    
    def _try_browse_search(self, course_code: str, term: str = None) -> List[Dict]:
        """Try browsing main page and syllabus library"""
        try:
            # Try the actual syllabus library page
            library_url = f"{self.base_url}/en-US/syllabus-library"
            response = self.session.get(library_url, timeout=10)
            if response.status_code == 200:
                soup = BeautifulSoup(response.text, 'html.parser')
                # Look for embedded JSON data (common in Angular apps)
                scripts = soup.find_all('script', type='application/json')
                for script in scripts:
                    try:
                        data = json.loads(script.string or '')
                        syllabi = self._extract_from_json_data(data, course_code)
                        if syllabi:
                            return syllabi
                    except Exception:
                        continue
                
                # Also try to find course links in the page
                course_links = soup.find_all('a', href=re.compile(rf'{course_code.replace(" ", "")}', re.I))
                if course_links:
                    syllabi = []
                    for link in course_links[:5]:
                        href = link.get('href', '')
                        title = link.get_text(strip=True)
                        if course_code.upper() in title.upper():
                            syllabi.append({
                                'course_code': course_code,
                                'title': title,
                                'url': href if href.startswith('http') else f"{self.base_url}{href}",
                                'description': '',
                                'instructor': '',
                                'source': 'GGC Simple Syllabus'
                            })
                    if syllabi:
                        return syllabi
        except Exception as e:
            logger.debug(f"Browse search failed: {e}")
        return []

    def _try_playwright_search(self, course_code: str, term: str = None) -> List[Dict]:
        """Render the SPA with Playwright and scrape dynamic content."""
        syllabi: List[Dict] = []

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                )
                page = context.new_page()

                subject, number, canonical = self._parse_course_code(course_code)
                query_variants = [course_code, canonical, f"{subject}{number}", subject, number]
                urls = []
                for q in query_variants:
                    cleaned = " ".join((q or '').split()).strip()
                    if not cleaned:
                        continue
                    urls.append(f"{self.base_url}/en-US/syllabus-library?q={cleaned.replace(' ', '+')}")
                urls.append(f"{self.base_url}/en-US/syllabus-library")

                seen_urls = set()
                for search_url in urls:
                    if search_url in seen_urls:
                        continue
                    seen_urls.add(search_url)

                    page.goto(search_url, wait_until='domcontentloaded', timeout=30000)

                    try:
                        page.wait_for_load_state('networkidle', timeout=8000)
                    except Exception:
                        # Some SPAs keep background requests open; continue with current DOM.
                        pass

                    # Best-effort: use page search input if present.
                    try:
                        search_box = page.locator("input[placeholder*='Looking'], input[type='search'], input[type='text']").first
                        if search_box.count() > 0 and canonical:
                            search_box.fill(canonical)
                            page.keyboard.press('Enter')
                            page.wait_for_timeout(1800)
                    except Exception:
                        pass

                    html = page.content()
                    soup = BeautifulSoup(html, 'html.parser')

                    syllabi.extend(self._extract_from_angular_page(soup, course_code))

                    for script in soup.find_all('script', type='application/json'):
                        try:
                            data = json.loads(script.string or '')
                            syllabi.extend(self._extract_from_json_data(data, course_code))
                        except Exception:
                            continue

                    # Fallback extraction from links that likely reference syllabi.
                    for link in soup.find_all('a', href=True):
                        title = link.get_text(' ', strip=True)
                        href = link.get('href', '')
                        url = href if href.startswith('http') else f"{self.base_url}{href}"

                        text_blob = f"{title} {href}"
                        if canonical and canonical.upper() not in text_blob.upper():
                            if subject and subject.upper() not in text_blob.upper():
                                continue

                        syllabi.append({
                            'course_code': canonical or course_code,
                            'title': title or (canonical or course_code),
                            'url': url,
                            'description': '',
                            'instructor': '',
                            'source': 'GGC Simple Syllabus (Playwright)'
                        })

                context.close()
                browser.close()
        except Exception as e:
            logger.debug(f"Playwright search failed: {e}")

        return syllabi
    
    def _extract_from_angular_page(self, soup: BeautifulSoup, course_code: str) -> List[Dict]:
        """Extract syllabus info from Angular-rendered page"""
        syllabi = []
        
        # Look for common Angular Material patterns
        # Based on the HTML you provided, look for mat-* elements
        course_cards = soup.find_all(['div', 'mat-card'], class_=re.compile(r'course|syllabus|card', re.I))
        
        for card in course_cards:
            # Try to extract course information
            title_elem = card.find(['h1', 'h2', 'h3', 'h4', 'span'], class_=re.compile(r'title|name', re.I))
            if not title_elem:
                title_elem = card.find('mat-card-title') or card.find('h3')
            
            title = title_elem.get_text(strip=True) if title_elem else course_code
            
            # Look for links
            link_elem = card.find('a', href=True)
            link = ''
            if link_elem:
                href = link_elem.get('href', '')
                link = href if href.startswith('http') else f"{self.base_url}{href}"
            
            text_blob = card.get_text(' ', strip=True)
            if title and course_code.upper() in text_blob.upper():
                syllabi.append({
                    'course_code': course_code,
                    'title': title,
                    'url': link or self.base_url,
                    'description': text_blob[:300],
                    'instructor': '',
                    'source': 'GGC Simple Syllabus'
                })
        
        return syllabi
    
    def _collect_candidate_items(self, data: Any) -> List[Dict]:
        """Walk nested API payloads and gather dictionary-like syllabus candidates."""
        found: List[Dict] = []

        if isinstance(data, dict):
            found.append(data)
            for _, value in data.items():
                if isinstance(value, (dict, list)):
                    found.extend(self._collect_candidate_items(value))
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, (dict, list)):
                    found.extend(self._collect_candidate_items(item))

        return found

    def _parse_api_response(self, data: dict, course_code: str) -> List[Dict]:
        """Parse API JSON response"""
        syllabi = []

        subject, number, canonical = self._parse_course_code(course_code)
        items = self._collect_candidate_items(data)

        for item in items:
            if isinstance(item, dict):
                title = item.get('title', item.get('name', canonical or course_code))
                item_text = f"{title} {json.dumps(item, default=str)}"
                if self._matches_course(item_text, subject, number):
                    raw_url = item.get('url') or item.get('syllabus_url') or item.get('link') or self.base_url
                    if raw_url and not str(raw_url).startswith('http'):
                        raw_url = f"{self.base_url}{raw_url}"

                    syllabi.append({
                        'course_code': canonical or course_code,
                        'title': title,
                        'url': raw_url,
                        'description': item.get('description', item.get('summary', '')),
                        'instructor': item.get('instructor', item.get('professor', '')),
                        'source': 'GGC Simple Syllabus'
                    })
        
        return syllabi
    
    def _extract_from_json_data(self, data: dict, course_code: str) -> List[Dict]:
        """Extract from embedded JSON data"""
        return self._parse_api_response(data, course_code)
    
    def _extract_syllabus_info(self, element, course_code: str) -> Optional[Dict]:
        """Extract syllabus information from HTML element"""
        try:
            # Extract title
            title_elem = element.find(['h1', 'h2', 'h3', 'h4'], class_=re.compile(r'title|name', re.I))
            title = title_elem.get_text(strip=True) if title_elem else course_code
            
            # Extract link
            link_elem = element.find('a', href=True) if element.name != 'a' else element
            link = link_elem.get('href', '') if link_elem else ''
            if link and not link.startswith('http'):
                link = f"{self.base_url}{link}"
            
            # Extract description/text
            desc_elem = element.find(['p', 'div'], class_=re.compile(r'description|summary', re.I))
            description = desc_elem.get_text(strip=True) if desc_elem else ''
            
            # Extract instructor
            instructor_elem = element.find(['span', 'div'], class_=re.compile(r'instructor|professor', re.I))
            instructor = instructor_elem.get_text(strip=True) if instructor_elem else ''
            
            return {
                'course_code': course_code,
                'title': title,
                'url': link,
                'description': description,
                'instructor': instructor,
                'source': 'GGC Simple Syllabus'
            }
        except Exception as e:
            logger.debug(f"Error extracting syllabus info: {e}")
            return None
    
    def _extract_from_page_content(self, soup: BeautifulSoup, course_code: str) -> Optional[Dict]:
        """Fallback: extract information from page content"""
        try:
            title = soup.find('title')
            title_text = title.get_text(strip=True) if title else course_code
            
            # Extract main content
            main_content = soup.find('main') or soup.find('body')
            description = ''
            if main_content:
                paragraphs = main_content.find_all('p', limit=3)
                description = ' '.join([p.get_text(strip=True) for p in paragraphs])
            
            return {
                'course_code': course_code,
                'title': title_text,
                'url': self.base_url,
                'description': description[:500],  # Limit description length
                'instructor': '',
                'source': 'GGC Simple Syllabus'
            }
        except Exception as e:
            logger.debug(f"Error extracting from page content: {e}")
            return None
    
    def get_syllabus_content(self, syllabus_url: str) -> Optional[str]:
        """Get full content of a specific syllabus"""
        try:
            response = self.session.get(syllabus_url, timeout=10)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Remove scripts and styles
            for script in soup(["script", "style"]):
                script.decompose()
            
            # Get text content
            text = soup.get_text()
            
            # Clean up whitespace
            lines = (line.strip() for line in text.splitlines())
            chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
            text = ' '.join(chunk for chunk in chunks if chunk)
            
            return text
        except Exception as e:
            logger.error(f"Error getting syllabus content from {syllabus_url}: {e}")
            return None
