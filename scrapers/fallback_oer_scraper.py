"""
Fallback OER source for course searches.

This source is intentionally broad. It returns known open resource hubs,
subject-specific textbook links, and catalog search pages when ALG is sparse.
"""
import re
import logging
import requests
from typing import Dict, List, Optional, Tuple


logger = logging.getLogger(__name__)


class FallbackOERScraper:
    """Return broad, known OER resources when primary scraping is sparse."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0'
        })
        self.url_timeout = 8
        self.not_found_markers = [
            'page not found',
            'not found',
            'no sources found',
            'no found sources',
            '404',
        ]

    def _url_is_live(self, url: str) -> bool:
        """Return True when URL resolves to a valid page and is not an empty/no-source page."""
        if not url or not re.match(r'^https?://', url, re.I):
            return False

        try:
            head_response = self.session.head(url, allow_redirects=True, timeout=self.url_timeout)
            if head_response.status_code >= 400 and head_response.status_code != 405:
                return False
        except Exception:
            # Some hosts block HEAD; fall through to GET.
            pass

        try:
            response = self.session.get(url, allow_redirects=True, timeout=self.url_timeout)
            if response.status_code >= 400:
                return False

            content_type = (response.headers.get('Content-Type') or '').lower()
            if 'text/html' in content_type:
                snippet = (response.text or '')[:4000].lower()
                if any(marker in snippet for marker in self.not_found_markers):
                    return False

            return True
        except Exception:
            return False

    def _filter_live_resources(self, resources: List[Dict]) -> List[Dict]:
        """Drop resources that resolve to dead pages or not-found placeholders."""
        filtered: List[Dict] = []
        for item in resources:
            url = (item.get('url') or '').strip()
            if not self._url_is_live(url):
                logger.info(f"Skipping unavailable fallback resource: {url}")
                continue
            filtered.append(item)
        return filtered

    def _score_resource(self, resource: Dict, subject: str, number: str, canonical: str) -> float:
        """Lightweight ranking so targeted resources beat broad catalog pages."""
        title = (resource.get('title') or '').lower()
        description = (resource.get('description') or '').lower()
        url = (resource.get('url') or '').lower()
        text = f"{title} {description} {url}"

        score = 0.0

        if canonical.lower() in text:
            score += 5.0
        if subject.lower() in text:
            score += 2.0
        if number.lower() in text:
            score += 2.0

        # Prefer concrete resources over broad search/catalog entry pages.
        generic_hints = ['search?', '/subjects/', 'materials.htm?', '/opentextbooks/search']
        if any(hint in url for hint in generic_hints):
            score -= 1.5

        # Recognize focused learning content links.
        targeted_hints = [
            '/details/books/',
            'writingspaces.org',
            'americanyawp.com',
            'smarthistory.org',
            'runestone.academy',
            'opentextbc.ca',
            'lumenlearning.com',
        ]
        if any(hint in url for hint in targeted_hints):
            score += 2.0

        return score

    def _course_number_resources(self, course_code: str, subject: str, number: str) -> List[Dict]:
        """Return topic-cluster resources for specific course numbers."""
        subject_lower = (subject or '').lower()
        number_upper = (number or '').upper()
        resources: List[Dict] = []

        if subject_lower == 'biol' and number_upper.startswith('1101'):
            resources.extend([
                {
                    'title': 'Biology for AP Courses - OpenStax',
                    'description': f'Foundational cell biology and genetics coverage aligned to {course_code}.',
                    'url': 'https://openstax.org/details/books/biology-ap-courses',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Intro Biology Collection for {course_code}',
                    'description': f'Introductory biology search cluster tuned for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=intro+biology+cell+genetics',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'biol' and number_upper.startswith('1102'):
            resources.extend([
                {
                    'title': 'Environmental Science 2e - OpenStax',
                    'description': f'Ecology, biodiversity, and systems topics that support {course_code}.',
                    'url': 'https://openstax.org/details/books/environmental-science-2e',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Ecology and Evolution Resources for {course_code}',
                    'description': f'Biology II style resource cluster for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=biology+ecology+evolution',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'engl' and number_upper.startswith('1101'):
            resources.extend([
                {
                    'title': 'Writing for Success - Open Textbook',
                    'description': f'Composition and rhetorical writing practice for {course_code}.',
                    'url': 'https://opentextbc.ca/writingforsuccess/',
                    'license': 'CC BY',
                    'author': 'Open Textbook BC',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Composition and Rhetoric for {course_code}',
                    'description': f'Composition-focused search hub for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=composition+rhetoric+writing',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'engl' and number_upper.startswith('1102'):
            resources.extend([
                {
                    'title': 'Introduction to Literature - Lumen Learning',
                    'description': f'Literature analysis support materials for {course_code}.',
                    'url': 'https://courses.lumenlearning.com/suny-introliterature/',
                    'license': 'CC BY',
                    'author': 'Lumen Learning',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Literature and Research Writing for {course_code}',
                    'description': f'Literature and source-based writing resources for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=literature+analysis+research+writing',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'hist' and number_upper.startswith('2111'):
            resources.extend([
                {
                    'title': 'U.S. History Volume 1 - OpenStax',
                    'description': f'Early U.S. history focus (to Reconstruction) for {course_code}.',
                    'url': 'https://openstax.org/details/books/us-history-volume-1',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Early U.S. History Resources for {course_code}',
                    'description': f'Early American history cluster aligned to {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=early+american+history+colonial+reconstruction',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'hist' and number_upper.startswith('2112'):
            resources.extend([
                {
                    'title': 'U.S. History Volume 2 - OpenStax',
                    'description': f'Modern U.S. history focus (post-Reconstruction) for {course_code}.',
                    'url': 'https://openstax.org/details/books/us-history-volume-2',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Modern U.S. History Resources for {course_code}',
                    'description': f'Modern U.S. history cluster aligned to {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=modern+us+history+reconstruction+present',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower == 'arts' and number_upper.startswith('1100'):
            resources.extend([
                {
                    'title': 'Art Appreciation - Lumen Learning',
                    'description': f'Foundational art appreciation materials for {course_code}.',
                    'url': 'https://courses.lumenlearning.com/suny-artappreciation/',
                    'license': 'CC BY',
                    'author': 'Lumen Learning',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': f'OER Commons Art Appreciation for {course_code}',
                    'description': f'Art appreciation resource cluster for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=art+appreciation+visual+analysis',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        if subject_lower in {'itec', 'comp', 'cs'} and number_upper.startswith('1001'):
            resources.extend([
                {
                    'title': 'Digital Literacy - Open Educational Resources',
                    'description': f'Digital literacy and computing fundamentals resources for {course_code}.',
                    'url': 'https://oercommons.org/search?search_source=site&f.search=digital+literacy+computer+fundamentals',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Computer Applications OER Collection',
                    'description': f'Computer applications and intro IT resources for {course_code}.',
                    'url': 'https://open.umn.edu/opentextbooks/subjects/computer-science',
                    'license': 'CC BY',
                    'author': 'Open Textbook Library',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ])

        return resources

    def _parse_course_code(self, course_code: str) -> Tuple[str, str, str]:
        if not course_code:
            return '', '', ''

        match = re.match(r"^\s*([A-Za-z]{3,5})\s*[- ]?([0-9]{4}[A-Za-z]?)\s*$", course_code)
        if not match:
            return '', '', ''

        subject = match.group(1).upper()
        number = match.group(2).upper()
        return subject, number, f"{subject} {number}"

    def _base_resources(self, course_code: str, subject: str) -> List[Dict]:
        subject_lower = subject.lower()
        query = course_code.replace(' ', '+')

        return [
            {
                'title': f'OpenStax {subject} Subject Page',
                'description': f'OpenStax subject catalog entry for {course_code}.',
                'url': f'https://openstax.org/subjects/{subject_lower}',
                'license': 'CC BY',
                'author': 'OpenStax',
                'source': 'Fallback OER Source',
                'query': course_code,
            },
            {
                'title': f'OER Commons search for {course_code}',
                'description': f'Broad OER Commons search results for {course_code}.',
                'url': f'https://oercommons.org/search?search_source=site&f.search={query}',
                'license': 'CC BY',
                'author': 'OER Commons',
                'source': 'Fallback OER Source',
                'query': course_code,
            },
            {
                'title': f'MERLOT resources for {course_code}',
                'description': f'MERLOT search hub for {course_code}.',
                'url': f'https://www.merlot.org/merlot/materials.htm?keywords={query}',
                'license': 'Unknown',
                'author': 'MERLOT',
                'source': 'Fallback OER Source',
                'query': course_code,
            },
            {
                'title': f'Open Textbook Library search for {course_code}',
                'description': f'Open Textbook Library search page for {course_code}.',
                'url': f'https://open.umn.edu/opentextbooks/search?search_api_fulltext={query}',
                'license': 'CC BY',
                'author': 'Open Textbook Library',
                'source': 'Fallback OER Source',
                'query': course_code,
            },
            {
                'title': f'LibreTexts {subject} materials',
                'description': f'LibreTexts subject hub for {course_code} and related courses.',
                'url': f'https://libretexts.org/',
                'license': 'CC BY',
                'author': 'LibreTexts',
                'source': 'Fallback OER Source',
                'query': course_code,
            },
        ]

    def _subject_resources(self, course_code: str, subject: str, number: str) -> List[Dict]:
        subject_lower = subject.lower()
        subject_num = number.lower()

        if subject_lower == 'biol':
            resources = [
                {
                    'title': 'Biology 2e - OpenStax',
                    'description': f'Free biology textbook covering core biology topics for {course_code}.',
                    'url': 'https://openstax.org/details/books/biology-2e',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Concepts of Biology - OpenStax',
                    'description': f'Introductory biology textbook for {course_code}.',
                    'url': 'https://openstax.org/details/books/concepts-biology',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Biology LibreTexts',
                    'description': f'Open biology library with topic-specific chapters for {course_code}.',
                    'url': 'https://bio.libretexts.org/',
                    'license': 'CC BY',
                    'author': 'LibreTexts',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'CK-12 Biology',
                    'description': f'Adaptable biology resource set for {course_code}.',
                    'url': 'https://www.ck12.org/biology/',
                    'license': 'CC BY-NC',
                    'author': 'CK-12',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Anatomy and Physiology - OpenStax',
                    'description': f'Human anatomy and physiology textbook that can support {course_code}.',
                    'url': 'https://openstax.org/details/books/anatomy-and-physiology',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ]

            if subject_num.startswith('1101') or subject_num.startswith('1102'):
                resources.append({
                    'title': 'College Biology Lab Resources - LibreTexts',
                    'description': f'Lab-oriented biology support materials for {course_code}.',
                    'url': 'https://bio.libretexts.org/Learning_Objects/Student_Resources',
                    'license': 'CC BY',
                    'author': 'LibreTexts',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })

            return resources

        if subject_lower == 'engl':
            resources = [
                {
                    'title': 'Writing Guide with Handbook - OpenStax',
                    'description': f'Composition and research writing guide suitable for {course_code}.',
                    'url': 'https://openstax.org/details/books/writing-guide',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Writing Spaces',
                    'description': f'Open readings on writing and rhetoric for {course_code}.',
                    'url': 'https://writingspaces.org/',
                    'license': 'CC BY-NC-SA',
                    'author': 'Writing Spaces',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Writing and Literature - Open Textbook Library',
                    'description': f'Writing and literature open text for {course_code}.',
                    'url': 'https://open.umn.edu/opentextbooks/textbooks/writing-and-literature',
                    'license': 'CC BY',
                    'author': 'Open Textbook Library',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Purdue OWL',
                    'description': f'Writing, grammar, research, and citation help for {course_code}.',
                    'url': 'https://owl.purdue.edu/',
                    'license': 'Unknown',
                    'author': 'Purdue University',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ]

            if subject_num.startswith('1101'):
                resources.append({
                    'title': 'Writing Spaces: Readings on Writing',
                    'description': f'Composition and rhetoric readings aligned with {course_code}.',
                    'url': 'https://writingspaces.org/',
                    'license': 'CC BY-NC-SA',
                    'author': 'Writing Spaces',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })
            elif subject_num.startswith('1102'):
                resources.append({
                    'title': 'Open Anthology of Earlier American Literature',
                    'description': f'Literature anthology useful for second-semester composition or literature work in {course_code}.',
                    'url': 'https://pressbooks.pub/americanlit/',
                    'license': 'CC BY',
                    'author': 'Various',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })

            return resources

        if subject_lower == 'hist':
            resources = [
                {
                    'title': 'U.S. History - OpenStax',
                    'description': f'Coverage of U.S. history useful for {course_code}.',
                    'url': 'https://openstax.org/details/books/us-history',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'The American Yawp',
                    'description': f'Free, collaborative U.S. history text relevant to {course_code}.',
                    'url': 'https://www.americanyawp.com/',
                    'license': 'CC BY-SA',
                    'author': 'The American Yawp',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Open Textbook Library - History Search',
                    'description': f'History open textbooks search entry for {course_code}.',
                    'url': 'https://open.umn.edu/opentextbooks/subjects/history',
                    'license': 'CC BY',
                    'author': 'Open Textbook Library',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'The American Yawp',
                    'description': f'Collaborative U.S. history text relevant to {course_code}.',
                    'url': 'https://www.americanyawp.com/',
                    'license': 'CC BY-SA',
                    'author': 'The American Yawp',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ]

            if subject_num.startswith('2111'):
                resources.append({
                    'title': 'U.S. History, Volume 1 - OpenStax',
                    'description': f'Early U.S. history coverage for {course_code}.',
                    'url': 'https://openstax.org/details/books/us-history',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })
            elif subject_num.startswith('2112'):
                resources.append({
                    'title': 'U.S. History, Volume 2 - OpenStax',
                    'description': f'Later U.S. history coverage for {course_code}.',
                    'url': 'https://openstax.org/details/books/us-history',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })

            return resources

        if subject_lower in {'itec', 'comp', 'cs'}:
            return [
                {
                    'title': 'Introduction to Computer Science - OpenStax',
                    'description': f'Intro to CS text for {course_code}.',
                    'url': 'https://openstax.org/details/books/introduction-computer-science',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Open Textbook for Computer Science',
                    'description': f'Broader computer science catalog entry for {course_code}.',
                    'url': 'https://open.umn.edu/opentextbooks/subjects/computer-science',
                    'license': 'CC BY',
                    'author': 'Open Textbook Library',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Think Python 2e',
                    'description': f'Introductory Python text that can support {course_code}.',
                    'url': 'https://greenteapress.com/wp/think-python-2e/',
                    'license': 'CC BY-NC',
                    'author': 'Allen Downey',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'How to Think Like a Computer Scientist',
                    'description': f'Programming and computational thinking resource for {course_code}.',
                    'url': 'https://runestone.academy/ns/books/published/thinkcspy/index.html',
                    'license': 'CC BY-NC-SA',
                    'author': 'Runestone Academy',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ]

        if subject_lower == 'arts':
            resources = [
                {
                    'title': 'Art History - OpenStax',
                    'description': f'Art history textbook that can support {course_code}.',
                    'url': 'https://openstax.org/details/books/art-history',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Smarthistory',
                    'description': f'Free art history learning resources for {course_code}.',
                    'url': 'https://smarthistory.org/',
                    'license': 'CC BY-NC-SA',
                    'author': 'Smarthistory',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
                {
                    'title': 'Khan Academy Art History',
                    'description': f'Illustrated art history and appreciation materials for {course_code}.',
                    'url': 'https://www.khanacademy.org/humanities/art-history',
                    'license': 'CC BY-NC-SA',
                    'author': 'Khan Academy',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                },
            ]

            if subject_num.startswith('1100'):
                resources.append({
                    'title': 'Art Appreciation - OpenStax/Open resources',
                    'description': f'General art appreciation support for {course_code}.',
                    'url': 'https://openstax.org/',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'Fallback OER Source',
                    'query': course_code,
                })

            return resources

        return []

    def search_resources(self, course_code: str, term: Optional[str] = None, syllabus_info: Optional[Dict] = None) -> List[Dict]:
        subject, number, canonical = self._parse_course_code(course_code)
        if not canonical:
            return []

        resources: List[Dict] = []
        resources.extend(self._course_number_resources(canonical, subject, number))
        resources.extend(self._subject_resources(canonical, subject, number))
        resources.extend(self._base_resources(canonical, subject))

        if syllabus_info:
            title = syllabus_info.get('title', '')
            description = syllabus_info.get('description', '')
            if title or description:
                resources.append({
                    'title': f'OER Commons search for {title or canonical}',
                    'description': f'Search resources aligned to the syllabus title and description for {canonical}.',
                    'url': f'https://oercommons.org/search?search_source=site&f.search={(title or canonical).replace(" ", "+")}',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'Fallback OER Source',
                    'query': canonical,
                })

        if term:
            term_clean = ' '.join(term.split())
            resources.append({
                'title': f'OER search results for {term_clean}',
                'description': f'Term-specific search hub that may surface up-to-date editions for {canonical}.',
                'url': f'https://oercommons.org/search?search_source=site&f.search={(canonical + " " + term_clean).replace(" ", "+")}',
                'license': 'CC BY',
                'author': 'OER Commons',
                'source': 'Fallback OER Source',
                'query': canonical,
            })

        unique: Dict[str, Dict] = {}
        for resource in resources:
            title = (resource.get('title') or '').strip().lower()
            url = (resource.get('url') or '').strip().lower()
            key = url or title
            if not key or key in unique:
                continue
            unique[key] = resource

        ranked: List[Dict] = list(unique.values())
        for item in ranked:
            item['_fallback_score'] = self._score_resource(item, subject, number, canonical)

        ranked.sort(key=lambda x: x.get('_fallback_score', 0), reverse=True)
        for item in ranked:
            item.pop('_fallback_score', None)

        return self._filter_live_resources(ranked)