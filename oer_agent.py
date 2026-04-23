"""
Main OER AI Agent
Orchestrates the complete workflow: syllabus analysis, OER search, evaluation, and reporting
"""
import time
import re
from typing import Dict, List, Optional
import logging

from config import Config
from scrapers.syllabus_scraper import SyllabusScraper
from scrapers.alg_scraper import ALGScraper
from scrapers.fallback_oer_scraper import FallbackOERScraper
from llm.llm_client import LLMClient
from evaluators.rubric_evaluator import RubricEvaluator
from evaluators.license_checker import LicenseChecker
from utils.logger import UsageLogger

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class OERAgent:
    """Main AI agent for OER identification and evaluation"""
    
    def __init__(self, llm_provider=None, llm_model=None, use_selenium=False):
        """
        Initialize the OER Agent
        
        Args:
            llm_provider: LLM provider ('openai', 'anthropic', etc.)
            llm_model: Specific model to use
            use_selenium: If True, use Selenium scraper (requires selenium package)
        """
        self.config = Config()
        
        # Use Selenium scraper only if requested and available
        if use_selenium:
            try:
                from scrapers.syllabus_scraper_selenium import SyllabusScraperSelenium
                self.syllabus_scraper = SyllabusScraperSelenium(self.config.SYLLABUS_BASE_URL)
                logger.info("Using Selenium scraper for JavaScript-rendered content")
            except ImportError:
                logger.warning("Selenium not available, falling back to regular scraper")
                self.syllabus_scraper = SyllabusScraper(self.config.SYLLABUS_BASE_URL)
        else:
            self.syllabus_scraper = SyllabusScraper(self.config.SYLLABUS_BASE_URL)
        self.alg_scraper = ALGScraper(self.config.ALG_BASE_URL)
        self.fallback_oer_scraper = FallbackOERScraper()
        self.llm = LLMClient(
            provider=llm_provider or self.config.DEFAULT_LLM_PROVIDER,
            model=llm_model or self.config.DEFAULT_MODEL
        )
        self.rubric_evaluator = RubricEvaluator(self.config.RUBRIC_CRITERIA)
        self.license_checker = LicenseChecker()
        self.logger = UsageLogger(self.config.LOG_DIR)
        
        # ALG Scraper optimization settings
        self.max_retries = 3
        self.retry_delay = 1.0
        self.max_resources_to_evaluate = 25

    def _resource_identity(self, resource: Dict) -> str:
        title = (resource.get('title') or '').strip().lower()
        url = (resource.get('url') or '').strip().lower()
        return url or title

    def _filter_unavailable_resources(self, resources: List[Dict], stage: str) -> List[Dict]:
        """Drop resources with dead URLs so they do not flow into evaluation/output."""
        if not resources:
            return []

        filtered: List[Dict] = []
        dropped = 0

        for resource in resources:
            if not isinstance(resource, dict):
                dropped += 1
                continue

            url = (resource.get('url') or '').strip()
            # Keep items without URL if they have a title; downstream may still enrich/fallback.
            if not url:
                if resource.get('title'):
                    filtered.append(resource)
                else:
                    dropped += 1
                continue

            try:
                if self.fallback_oer_scraper._url_is_live(url):
                    filtered.append(resource)
                else:
                    dropped += 1
            except Exception:
                # If availability check fails unexpectedly, keep the resource to avoid data loss.
                filtered.append(resource)

        if dropped:
            logger.info(f"Filtered out {dropped} unavailable resources during {stage}")

        return filtered

    def _filter_unavailable_identified(self, identified_resources: List[Dict], stage: str) -> List[Dict]:
        """Drop identified resources whose embedded resource URL is unavailable."""
        if not identified_resources:
            return []

        kept: List[Dict] = []
        dropped = 0
        for item in identified_resources:
            if not isinstance(item, dict):
                dropped += 1
                continue

            resource = item.get('resource', {})
            if not isinstance(resource, dict):
                dropped += 1
                continue

            url = (resource.get('url') or '').strip()
            if not url:
                # Keep if title exists; some entries may be enriched later.
                if resource.get('title'):
                    kept.append(item)
                else:
                    dropped += 1
                continue

            try:
                if self.fallback_oer_scraper._url_is_live(url):
                    kept.append(item)
                else:
                    dropped += 1
            except Exception:
                kept.append(item)

        if dropped:
            logger.info(f"Filtered out {dropped} unavailable identified resources during {stage}")

        return kept

    def _merge_additional_resources(self, base_items: List[Dict], candidates: List[Dict], limit: int, course_code: str) -> List[Dict]:
        seen = {self._resource_identity(item.get('resource', {})) for item in base_items if isinstance(item, dict)}
        merged = list(base_items)

        for resource in candidates:
            if len(merged) >= limit:
                break
            if not isinstance(resource, dict):
                continue

            key = self._resource_identity(resource)
            if not key or key in seen:
                continue

            merged.append({
                'resource': resource,
                'relevance_explanation': f'Resource for {course_code}',
                'identified_by': 'supplemental'
            })
            seen.add(key)

        return merged

    def _combine_sparse_resources(self, course_code: str, term: Optional[str], syllabus_info: Dict, alg_resources: List[Dict]) -> List[Dict]:
        """Add fallback resources when ALG returns too few distinct candidates."""
        combined = list(alg_resources)
        if len(combined) >= 5:
            return combined

        fallback_resources = self.fallback_oer_scraper.search_resources(course_code, term, syllabus_info)
        logger.info(f"Fallback OER source found {len(fallback_resources)} resources for {course_code}")
        combined.extend(fallback_resources)

        unique = {}
        for resource in combined:
            if not isinstance(resource, dict):
                continue
            key = self._resource_identity(resource)
            if not key or key in unique:
                continue
            unique[key] = resource

        return list(unique.values())
    
    def _search_alg_with_validation(self, search_query: str, course_code: str) -> List[Dict]:
        """
        Search ALG Library with validation and error handling
        
        Args:
            search_query: Query string to search for
            course_code: Course code for context
        
        Returns:
            List of validated resources
        """
        try:
            resources = self.alg_scraper.search_resources(search_query, course_code)
            
            # Validate and filter resources
            validated = [r for r in resources if self._is_valid_resource(r)]
            logger.info(f"Validated {len(validated)} out of {len(resources)} ALG resources")
            
            return validated
        except Exception as e:
            logger.error(f"ALG scraper error for query '{search_query}': {e}")
            return []
    
    def _is_valid_resource(self, resource: Dict) -> bool:
        """
        Validate that a resource has required fields and quality
        
        Args:
            resource: Resource dictionary to validate
        
        Returns:
            True if resource is valid
        """
        if not isinstance(resource, dict):
            logger.warning(f"Resource is not a dict: {type(resource)}")
            return False
        
        # Check required fields
        has_title = bool(resource.get('title', '').strip())
        has_url = bool(resource.get('url', '').strip())
        
        if not (has_title or has_url):
            logger.debug(f"Resource missing title and URL: {resource}")
            return False
        
        # Validate URL format if present
        if has_url:
            url = resource.get('url', '').strip()
            if not (url.startswith('http://') or url.startswith('https://')):
                logger.debug(f"Invalid URL format: {url}")
                return False
        
        # Set default title if missing
        if not has_title and has_url:
            resource['title'] = resource.get('url', 'Resource').split('/')[-1]
        
        return True
    
    def _enrich_alg_resources(self, resources: List[Dict], course_code: str) -> List[Dict]:
        """
        Enrich resources with additional metadata if needed
        
        Args:
            resources: List of resources to enrich
            course_code: Course code for context
        
        Returns:
            Enriched resources list
        """
        enriched = []
        
        for resource in resources:
            if not isinstance(resource, dict):
                continue
            
            # Ensure basic fields exist
            if not resource.get('title'):
                resource['title'] = f'Resource from {resource.get("source", "ALG")}'
            
            if not resource.get('description'):
                resource['description'] = f'Open educational resource for {course_code}'
            
            if not resource.get('license'):
                resource['license'] = 'Unknown'
            
            enriched.append(resource)
        
        return enriched
    
    def find_oer_for_course(self, course_code: str, term: str = None) -> Dict:
        """
        Main method: Find and evaluate OER resources for a course
        
        Args:
            course_code: Course code (e.g., 'ENGL 1101')
            term: Optional term (e.g., 'Fall 2025')
        
        Returns:
            Complete results with OER recommendations and evaluations
        """
        start_time = time.time()
        
        try:
            logger.info(f"Starting OER search for {course_code}")
            
            # Step 1: Get syllabus information
            logger.info("Step 1: Fetching syllabus information...")
            syllabi = self.syllabus_scraper.search_course(course_code, term)
            
            if not syllabi:
                logger.warning(f"No syllabi found for {course_code}")
                syllabi = [{'course_code': course_code, 'title': course_code, 'description': ''}]
            
            syllabus_info = syllabi[0]  # Use first syllabus found
            
            # Step 2: Search ALG Library for relevant resources
            logger.info("Step 2: Searching Open ALG Library...")
            search_query = f"{course_code} {syllabus_info.get('title', '')}"
            alg_resources = self._search_alg_with_validation(search_query, course_code)
            alg_resources = self._filter_unavailable_resources(alg_resources, 'initial_alg_search')
            logger.info(f"ALG scraper found {len(alg_resources)} valid resources for query: {search_query}")

            if len(alg_resources) < 5:
                alg_resources = self._combine_sparse_resources(course_code, term, syllabus_info, alg_resources)
                alg_resources = self._filter_unavailable_resources(alg_resources, 'sparse_pool_merge')
                logger.info(f"Combined sparse resource pool now has {len(alg_resources)} candidates")
            
            if not alg_resources:
                logger.warning(f"No resources found in ALG Library for {course_code}")
                # Try broader search
                subject = course_code.split()[0] if ' ' in course_code else course_code
                alg_resources = self._search_alg_with_validation(subject, course_code)
                alg_resources = self._filter_unavailable_resources(alg_resources, 'broader_alg_search')
                logger.info(f"Broader search found {len(alg_resources)} resources")
            
            # If scrapers return no resources, use LLM to suggest resources directly
            if not alg_resources:
                logger.info("No resources found via scrapers. Using LLM to suggest OER resources...")
                try:
                    alg_resources = self._get_llm_suggested_resources(course_code, syllabus_info)
                    logger.info(f"LLM suggested {len(alg_resources)} resources")
                    # Validate LLM suggestions
                    alg_resources = self._enrich_alg_resources(alg_resources, course_code)
                    alg_resources = self._filter_unavailable_resources(alg_resources, 'llm_suggestions')
                except Exception as e:
                    logger.warning(f"LLM suggestion failed: {e}. Using default suggestions.")
                    alg_resources = self._get_default_suggestions(course_code)
                    alg_resources = self._filter_unavailable_resources(alg_resources, 'default_suggestions_after_llm_failure')
                    logger.info(f"Using {len(alg_resources)} default suggestions")
            
            # Final fallback - always ensure we have at least some resources
            if not alg_resources:
                logger.warning("All methods failed. Creating minimal default resources.")
                alg_resources = self._get_default_suggestions(course_code)
                alg_resources = self._enrich_alg_resources(alg_resources, course_code)
                alg_resources = self._filter_unavailable_resources(alg_resources, 'final_default_fallback')
                logger.info(f"Created {len(alg_resources)} default resources as final fallback")
            
            # Step 3: Use LLM to identify most relevant resources (optional)
            logger.info("Step 3: Identifying relevant OER resources with AI...")
            identified_resources = []
            
            if alg_resources:
                try:
                    identified_resources = self.llm.identify_oer_resources(syllabus_info, alg_resources)
                    if not identified_resources:
                        raise Exception("LLM returned empty results")
                except Exception as e:
                    logger.warning(f"LLM identification failed: {e}. Using resources directly.")
                    # If LLM fails, use resources directly
                    identified_resources = [{'resource': r, 'relevance_explanation': f'Resource for {course_code}', 'identified_by': 'direct'} for r in alg_resources[: self.max_resources_to_evaluate]]

            if alg_resources:
                identified_resources = self._merge_additional_resources(
                    identified_resources,
                    alg_resources,
                    self.max_resources_to_evaluate,
                    course_code,
                )

            identified_resources = self._filter_unavailable_identified(
                identified_resources,
                'pre_evaluation',
            )
            
            # If no identified resources but we have alg_resources, use them directly
            if not identified_resources and alg_resources:
                logger.info("Using resources directly without LLM identification")
                identified_resources = [{'resource': r, 'relevance_explanation': f'Resource for {course_code}', 'identified_by': 'direct'} for r in alg_resources[: self.max_resources_to_evaluate]]
            
            # Step 4: Evaluate each identified resource
            logger.info("Step 4: Evaluating OER quality...")
            logger.info(f"Identified resources count: {len(identified_resources)}, ALG resources count: {len(alg_resources)}")
            evaluated_resources = []
            
            # Ensure we have resources to evaluate - CRITICAL FIX
            if not identified_resources and alg_resources:
                logger.info(f"Creating identified_resources from {len(alg_resources)} alg_resources")
                identified_resources = [{'resource': r, 'relevance_explanation': f'Resource for {course_code}', 'identified_by': 'direct'} for r in alg_resources[: self.max_resources_to_evaluate]]
                logger.info(f"Created {len(identified_resources)} identified_resources")
            
            # If still no identified_resources but we have alg_resources, force create them
            if not identified_resources and alg_resources:
                logger.warning("FORCE CREATING identified_resources from alg_resources")
                for r in alg_resources[: self.max_resources_to_evaluate]:
                    if r:  # Make sure resource is not None
                        identified_resources.append({
                            'resource': r,
                            'relevance_explanation': f'Resource for {course_code}',
                            'identified_by': 'force_created'
                        })
                logger.info(f"Force created {len(identified_resources)} identified_resources")
            
            logger.info(f"About to evaluate {len(identified_resources)} resources...")
            if not identified_resources:
                logger.error("ERROR: No identified_resources to evaluate! This should not happen.")
            
            for idx, identified in enumerate(identified_resources[: self.max_resources_to_evaluate]):
                try:
                    logger.info(f"Processing resource {idx+1}/{len(identified_resources)}")
                    resource = identified.get('resource', {})
                    
                    # Skip if resource is empty
                    if not resource:
                        logger.warning(f"Skipping empty resource at index {idx}")
                        continue
                    
                    # Ensure resource has at least a title or URL
                    if not resource.get('title') and not resource.get('url'):
                        logger.warning(f"Skipping resource with no title or URL: {resource}")
                        continue
                    
                    # Set default title if missing
                    if not resource.get('title'):
                        resource['title'] = resource.get('url', 'Untitled Resource')
                        logger.info(f"Set default title for resource: {resource['title']}")
                    
                    # Get detailed resource information if needed
                    if not resource.get('description') and resource.get('url'):
                        try:
                            details = self.alg_scraper.get_resource_details(resource['url'])
                            if details:
                                resource.update(details)
                        except Exception as e:
                            logger.debug(f"Could not get details for {resource.get('url')}: {e}")
                    
                    # LLM evaluation
                    llm_eval = {}
                    try:
                        llm_eval = self.llm.evaluate_oer_quality(resource, self.config.RUBRIC_CRITERIA)
                    except Exception as e:
                        logger.warning(f"LLM evaluation failed for {resource.get('title', 'Unknown')}: {e}")
                    
                    # Rubric evaluation (always works, doesn't need LLM)
                    try:
                        rubric_eval = self.rubric_evaluator.evaluate(resource, llm_eval)
                    except Exception as e:
                        logger.error(f"Rubric evaluation failed: {e}")
                        # Create minimal evaluation
                        rubric_eval = {
                            'criteria_evaluations': {},
                            'overall_score': 0,
                            'summary': 'Evaluation incomplete'
                        }
                    
                    # License check
                    try:
                        license_check = self.license_checker.check_license(resource)
                    except Exception as e:
                        logger.error(f"License check failed: {e}")
                        license_check = {
                            'has_open_license': False,
                            'license_type': 'Unknown',
                            'confidence': 'low',
                            'evidence': 'License check failed',
                            'details': ''
                        }
                    
                    # Combine evaluations
                    evaluated_resource = {
                        'resource': resource,
                        'relevance_explanation': identified.get('relevance_explanation', ''),
                        'llm_evaluation': llm_eval,
                        'rubric_evaluation': rubric_eval,
                        'license_check': license_check,
                        'integration_guidance': self._generate_integration_guidance(resource, rubric_eval, license_check)
                    }
                    
                    evaluated_resources.append(evaluated_resource)
                    logger.info(f"Successfully evaluated resource {idx+1}: {resource.get('title', 'Unknown')}")
                    
                except Exception as e:
                    logger.error(f"Error processing resource {idx+1}: {e}", exc_info=True)
                    # Even if evaluation fails, try to add resource with minimal data
                    try:
                        logger.info(f"Attempting to add resource {idx+1} with minimal evaluation")
                        resource = identified.get('resource', {})
                        if resource:
                            minimal_resource = {
                                'resource': resource,
                                'relevance_explanation': identified.get('relevance_explanation', f'Resource for {course_code}'),
                                'llm_evaluation': {},
                                'rubric_evaluation': {
                                    'resource': resource,
                                    'criteria_evaluations': {},
                                    'overall_score': 0,
                                    'summary': 'Evaluation failed - resource added with minimal data'
                                },
                                'license_check': {
                                    'has_open_license': False,
                                    'license_type': 'Unknown',
                                    'confidence': 'low',
                                    'evidence': 'Could not evaluate',
                                    'details': ''
                                },
                                'integration_guidance': f'Resource URL: {resource.get("url", "N/A")}\nNote: Full evaluation could not be completed.'
                            }
                            evaluated_resources.append(minimal_resource)
                            logger.info(f"Added resource {idx+1} with minimal evaluation: {resource.get('title', 'Unknown')}")
                    except Exception as e2:
                        logger.error(f"Failed to add resource even with minimal evaluation: {e2}")
                    continue
            
            logger.info(f"Created {len(evaluated_resources)} evaluated resources after main loop")
            
            # CRITICAL: If we still have no evaluated resources but have alg_resources, create them now
            if not evaluated_resources and alg_resources:
                logger.warning(f"EMERGENCY: No evaluated_resources but we have {len(alg_resources)} alg_resources. Creating evaluations now!")
                for idx, resource in enumerate(alg_resources[: self.max_resources_to_evaluate]):
                    try:
                        logger.info(f"[EMERGENCY] Creating evaluation {idx+1}/{min(self.max_resources_to_evaluate, len(alg_resources))} for: {resource.get('title', 'Unknown')}")
                        
                        # Ensure resource is valid
                        if not isinstance(resource, dict):
                            logger.warning(f"Resource {idx+1} is not a dict: {type(resource)}")
                            continue
                        
                        if not resource.get('title') and not resource.get('url'):
                            logger.warning(f"Resource {idx+1} has no title or URL")
                            resource['title'] = f'Resource {idx+1}'
                        
                        if not resource.get('title'):
                            resource['title'] = resource.get('url', f'Resource {idx+1}')
                        
                        # Evaluate
                        rubric_eval = self.rubric_evaluator.evaluate(resource, {})
                        license_check = self.license_checker.check_license(resource)
                        
                        evaluated_resource = {
                            'resource': resource,
                            'relevance_explanation': f'Resource for {course_code}',
                            'llm_evaluation': {},
                            'rubric_evaluation': rubric_eval,
                            'license_check': license_check,
                            'integration_guidance': self._generate_integration_guidance(resource, rubric_eval, license_check)
                        }
                        evaluated_resources.append(evaluated_resource)
                        logger.info(f"[EMERGENCY] Successfully added resource {idx+1}: {resource.get('title', 'Unknown')}")
                    except Exception as e:
                        logger.error(f"[EMERGENCY] Error evaluating resource {idx+1}: {e}", exc_info=True)
                        # Even if evaluation fails, add the resource with minimal info
                        try:
                            evaluated_resource = {
                                'resource': resource,
                                'relevance_explanation': f'Resource for {course_code}',
                                'llm_evaluation': {},
                                'rubric_evaluation': {
                                    'criteria_evaluations': {},
                                    'overall_score': 0,
                                    'summary': 'Evaluation incomplete due to error'
                                },
                                'license_check': {
                                    'has_open_license': False,
                                    'license_type': 'Unknown',
                                    'confidence': 'low',
                                    'evidence': 'Could not evaluate',
                                    'details': ''
                                },
                                'integration_guidance': f'Resource URL: {resource.get("url", "N/A")}'
                            }
                            evaluated_resources.append(evaluated_resource)
                            logger.info(f"Added resource with minimal evaluation: {resource.get('title', 'Unknown')}")
                        except Exception as e2:
                            logger.error(f"Failed to add resource even with minimal evaluation: {e2}")
            
            # Sort by overall quality score
            evaluated_resources.sort(
                key=lambda x: x['rubric_evaluation'].get('overall_score', 0),
                reverse=True
            )
            
            # FINAL SAFETY CHECK - BEFORE creating results dictionary
            # This MUST happen before results is created
            if not evaluated_resources:
                logger.warning("FINAL CHECK: No evaluated_resources! Creating default suggestions NOW.")
                try:
                    # Get default suggestions
                    if not alg_resources:
                        alg_resources = self._get_default_suggestions(course_code)
                        logger.info(f"Got {len(alg_resources)} default suggestions")
                    
                    # Evaluate default suggestions
                    for resource in alg_resources[: self.max_resources_to_evaluate]:
                        try:
                            logger.info(f"Evaluating default resource: {resource.get('title', 'Unknown')}")
                            rubric_eval = self.rubric_evaluator.evaluate(resource, {})
                            license_check = self.license_checker.check_license(resource)
                            evaluated_resources.append({
                                'resource': resource,
                                'relevance_explanation': f'Default OER suggestion for {course_code}',
                                'llm_evaluation': {},
                                'rubric_evaluation': rubric_eval,
                                'license_check': license_check,
                                'integration_guidance': self._generate_integration_guidance(resource, rubric_eval, license_check)
                            })
                            logger.info(f"Successfully added default resource: {resource.get('title', 'Unknown')}")
                        except Exception as e:
                            logger.error(f"Error processing default resource: {e}", exc_info=True)
                            # Add with minimal data
                            evaluated_resources.append({
                                'resource': resource,
                                'relevance_explanation': f'Default OER suggestion for {course_code}',
                                'llm_evaluation': {},
                                'rubric_evaluation': {'criteria_evaluations': {}, 'overall_score': 0, 'summary': 'Evaluation incomplete'},
                                'license_check': {'has_open_license': True, 'license_type': resource.get('license', 'CC BY'), 'confidence': 'medium', 'evidence': '', 'details': ''},
                                'integration_guidance': f"Resource URL: {resource.get('url', 'N/A')}"
                            })
                    
                    logger.info(f"Final safety check created {len(evaluated_resources)} evaluated resources")
                except Exception as e:
                    logger.error(f"Final safety check failed: {e}", exc_info=True)
                    # Last resort - create at least one resource
                    evaluated_resources = [{
                        'resource': {
                            'title': f'OER Resources for {course_code}',
                            'description': f'Search for open educational resources for {course_code}',
                            'url': 'https://alg.manifoldapp.org',
                            'license': 'CC BY',
                            'author': 'Various',
                            'source': 'Open ALG Library'
                        },
                        'relevance_explanation': f'General OER resources for {course_code}',
                        'llm_evaluation': {},
                        'rubric_evaluation': {'criteria_evaluations': {}, 'overall_score': 0, 'summary': 'Minimal evaluation'},
                        'license_check': {'has_open_license': True, 'license_type': 'CC BY', 'confidence': 'medium', 'evidence': '', 'details': ''},
                        'integration_guidance': f'Visit https://alg.manifoldapp.org to search for {course_code} resources'
                    }]
                    logger.info("Created last resort resource")
            
            # GUARANTEE we have at least one resource
            if not evaluated_resources:
                logger.error("CRITICAL: Still no evaluated_resources! Creating emergency resource.")
                evaluated_resources = [{
                    'resource': {
                        'title': f'OER Resources for {course_code}',
                        'description': f'Search for open educational resources for {course_code}',
                        'url': 'https://alg.manifoldapp.org',
                        'license': 'CC BY',
                        'author': 'Various',
                        'source': 'Emergency Fallback'
                    },
                    'relevance_explanation': f'Emergency fallback resource for {course_code}',
                    'llm_evaluation': {},
                    'rubric_evaluation': {'criteria_evaluations': {}, 'overall_score': 0, 'summary': 'Emergency evaluation'},
                    'license_check': {'has_open_license': True, 'license_type': 'CC BY', 'confidence': 'low', 'evidence': '', 'details': ''},
                    'integration_guidance': f'Visit https://alg.manifoldapp.org to search for {course_code} resources'
                }]
            
            # Step 5: Compile results - NOW that we're GUARANTEED to have evaluated_resources
            processing_time = time.time() - start_time
            
            # Final check before creating results
            logger.info(f"FINAL CHECK: {len(evaluated_resources)} evaluated_resources, {len(alg_resources)} alg_resources")
            
            results = {
                'course_code': course_code,
                'term': term,
                'syllabus_info': syllabus_info,
                'resources_found': len(alg_resources) if alg_resources else len(evaluated_resources),
                'resources_evaluated': len(evaluated_resources),
                'evaluated_resources': evaluated_resources,
                'summary': self._generate_summary(evaluated_resources),
                'processing_time_seconds': processing_time
            }
            
            # Debug: Log what we're returning
            logger.info(f"RETURNING: {len(evaluated_resources)} evaluated_resources")
            if evaluated_resources:
                logger.info(f"First resource title: {evaluated_resources[0].get('resource', {}).get('title', 'N/A')}")
            else:
                logger.error("CRITICAL ERROR: Returning 0 evaluated_resources after all checks!")
            
            # Log the query
            self.logger.log_query(
                course_code=course_code,
                query_type='oer_search',
                results=evaluated_resources,
                processing_time=processing_time,
                status='success'
            )
            
            logger.info(f"Completed OER search for {course_code} in {processing_time:.2f} seconds")
            return results
            
        except Exception as e:
            logger.error(f"Error in OER search for {course_code}: {e}", exc_info=True)
            processing_time = time.time() - start_time
            
            # Log error
            self.logger.log_query(
                course_code=course_code,
                query_type='oer_search',
                results=[],
                processing_time=processing_time,
                status='error'
            )
            
            return {
                'course_code': course_code,
                'error': str(e),
                'processing_time_seconds': processing_time
            }
    
    def _generate_integration_guidance(self, resource: Dict, rubric_eval: Dict, license_check: Dict) -> str:
        """Generate guidance for instructors on how to integrate the resource"""
        guidance = []
        
        # License information
        if license_check.get('has_open_license'):
            guidance.append(f"✓ Open License Confirmed: {license_check.get('license_type', 'Open')}")
        else:
            guidance.append(f"⚠ License Status: {license_check.get('license_type', 'Unknown')} - Verify before use")
        
        # Quality score
        overall_score = rubric_eval.get('overall_score', 0)
        if overall_score >= 4:
            guidance.append(f"✓ High Quality Resource (Score: {overall_score:.1f}/5.0)")
        elif overall_score >= 3:
            guidance.append(f"○ Moderate Quality Resource (Score: {overall_score:.1f}/5.0)")
        else:
            guidance.append(f"⚠ Lower Quality Resource (Score: {overall_score:.1f}/5.0) - Review carefully")
        
        # Strengths from evaluation
        if 'llm_evaluation' in rubric_eval and 'strengths' in rubric_eval['llm_evaluation']:
            strengths = rubric_eval['llm_evaluation']['strengths']
            if strengths:
                guidance.append(f"Key Strengths: {', '.join(strengths[:3])}")
        
        # Integration suggestions
        guidance.append(f"Resource URL: {resource.get('url', 'N/A')}")
        guidance.append("Consider: Review the resource content to determine best integration approach for your specific course needs.")
        
        return '\n'.join(guidance)
    
    def _get_llm_suggested_resources(self, course_code: str, syllabus_info: Dict) -> List[Dict]:
        """Use LLM to suggest OER resources when scrapers fail"""
        system_prompt = """You are an expert in open educational resources (OER). 
Suggest relevant OER resources for courses. Provide realistic resource suggestions with titles, 
descriptions, and URLs to common OER platforms like OpenStax, OER Commons, MERLOT, etc."""
        
        prompt = f"""Course: {course_code}
Title: {syllabus_info.get('title', course_code)}
Description: {syllabus_info.get('description', '')[:500]}

Suggest 5-10 relevant OER resources for this course. For each resource, provide:
1. Title
2. Brief description
3. URL (use a realistic OER platform URL like openstax.org, oercommons.org, etc.)
4. License type (e.g., CC BY, CC BY-SA)
5. Author/Publisher

Format as a numbered list."""
        
        try:
            response = self.llm.generate(prompt, system_prompt, max_tokens=2000)
        except Exception as e:
            logger.error(f"LLM generation failed: {e}")
            # Return some default suggestions
            return self._get_default_suggestions(course_code)
        
        if not response:
            return self._get_default_suggestions(course_code)
        
        # Parse LLM response into resource format
        resources = []
        lines = response.split('\n')
        current_resource = {}
        
        for line in lines:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            
            # Look for numbered items
            if re.match(r'^\d+[\.\)]', line):
                if current_resource:
                    resources.append(current_resource)
                current_resource = {
                    'title': '',
                    'description': '',
                    'url': '',
                    'license': 'CC BY',
                    'author': '',
                    'source': 'LLM Suggested',
                    'query': course_code
                }
                # Extract title (remove number)
                title = re.sub(r'^\d+[\.\)]\s*', '', line)
                current_resource['title'] = title[:200]
            
            elif current_resource:
                line_lower = line.lower()
                if 'url' in line_lower or 'http' in line_lower:
                    # Extract URL
                    url_match = re.search(r'https?://[^\s]+', line)
                    if url_match:
                        current_resource['url'] = url_match.group(0)
                elif 'license' in line_lower or 'cc' in line_lower:
                    # Extract license
                    license_match = re.search(r'CC\s*[A-Z\-]+', line, re.IGNORECASE)
                    if license_match:
                        current_resource['license'] = license_match.group(0)
                elif 'author' in line_lower or 'publisher' in line_lower:
                    # Extract author
                    author = re.sub(r'^(author|publisher):\s*', '', line, flags=re.IGNORECASE)
                    current_resource['author'] = author[:100]
                else:
                    # Add to description
                    if current_resource['description']:
                        current_resource['description'] += ' ' + line
                    else:
                        current_resource['description'] = line
                    current_resource['description'] = current_resource['description'][:500]
        
        if current_resource:
            resources.append(current_resource)
        
        # If parsing failed, create at least one resource with the response
        if not resources:
            resources.append({
                'title': f'OER Resources for {course_code}',
                'description': response[:500],
                'url': 'https://alg.manifoldapp.org',
                'license': 'CC BY',
                'author': 'Various',
                'source': 'LLM Suggested',
                'query': course_code
            })
        
        logger.info(f"LLM suggested {len(resources)} resources")
        return resources
    
    def _get_default_suggestions(self, course_code: str) -> List[Dict]:
        """Get default OER suggestions when LLM fails"""
        subject = course_code.split()[0] if ' ' in course_code else course_code
        course_num = course_code.split()[1] if ' ' in course_code else ''
        
        # Map common subjects to relevant OER platforms
        subject_lower = subject.lower()
        
        # Course-specific suggestions based on subject
        default_resources = []
        
        # Biology courses
        if 'biol' in subject_lower:
            if '1101' in course_num or '1102' in course_num:
                default_resources.extend([
                    {
                        'title': 'Biology 2e - OpenStax',
                        'description': f'Free, peer-reviewed biology textbook covering principles of biology, cell structure, genetics, evolution, and ecology. Suitable for {course_code}.',
                        'url': 'https://openstax.org/details/books/biology-2e',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    },
                    {
                        'title': 'Concepts of Biology - OpenStax',
                        'description': f'Introductory biology textbook covering basic biological concepts. Perfect for {course_code}.',
                        'url': 'https://openstax.org/details/books/concepts-biology',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    }
                ])
        
        # English courses
        elif 'engl' in subject_lower:
            if '1101' in course_num:
                default_resources.extend([
                    {
                        'title': 'Writing Guide with Handbook - OpenStax',
                        'description': f'Comprehensive writing guide for composition courses. Covers academic writing, research, and citation. Suitable for {course_code}.',
                        'url': 'https://openstax.org/details/books/writing-guide',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    },
                    {
                        'title': 'Writing Spaces: Readings on Writing',
                        'description': f'Open textbook series on writing, rhetoric, and composition. Free peer-reviewed essays for {course_code}.',
                        'url': 'https://writingspaces.org',
                        'license': 'CC BY-NC-SA',
                        'author': 'Writing Spaces',
                        'source': 'Writing Spaces',
                        'query': course_code
                    }
                ])
            elif '1102' in course_num:
                default_resources.extend([
                    {
                        'title': 'Writing and Literature - Open Textbook Library',
                        'description': f'Literature and composition textbook for second-semester English courses. Suitable for {course_code}.',
                        'url': 'https://open.umn.edu/opentextbooks/textbooks/writing-and-literature',
                        'license': 'CC BY',
                        'author': 'Various',
                        'source': 'Open Textbook Library',
                        'query': course_code
                    }
                ])
        
        # History courses
        elif 'hist' in subject_lower:
            if '2111' in course_num:
                default_resources.extend([
                    {
                        'title': 'U.S. History - OpenStax',
                        'description': f'Comprehensive U.S. History textbook covering from pre-Columbian times to present. Suitable for {course_code}.',
                        'url': 'https://openstax.org/details/books/us-history',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    }
                ])
            elif '2112' in course_num:
                default_resources.extend([
                    {
                        'title': 'U.S. History - OpenStax',
                        'description': f'U.S. History textbook covering Reconstruction to present. Suitable for {course_code}.',
                        'url': 'https://openstax.org/details/books/us-history',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    }
                ])
        
        # IT/Computing courses
        elif 'itec' in subject_lower or 'comp' in subject_lower or 'cs' in subject_lower:
            if '1001' in course_num:
                default_resources.extend([
                    {
                        'title': 'Introduction to Computer Science - OpenStax',
                        'description': f'Introduction to computer science covering programming fundamentals, algorithms, and data structures. Suitable for {course_code}.',
                        'url': 'https://openstax.org/details/books/introduction-computer-science',
                        'license': 'CC BY',
                        'author': 'OpenStax',
                        'source': 'OpenStax',
                        'query': course_code
                    },
                    {
                        'title': 'Think Python 2e',
                        'description': f'Free introduction to programming using Python. Perfect for {course_code}.',
                        'url': 'https://greenteapress.com/wp/think-python-2e/',
                        'license': 'CC BY-NC',
                        'author': 'Allen Downey',
                        'source': 'Green Tea Press',
                        'query': course_code
                    }
                ])
        
        # Arts courses
        elif 'arts' in subject_lower:
            default_resources.extend([
                {
                    'title': 'Art History - OpenStax',
                    'description': f'Art history textbook covering major art movements and works. Suitable for {course_code}.',
                    'url': 'https://openstax.org/details/books/art-history',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'OpenStax',
                    'query': course_code
                }
            ])
        
        # If no course-specific suggestions, add general ones
        if not default_resources:
            default_resources = [
                {
                    'title': f'OpenStax {subject} Resources',
                    'description': f'Free, peer-reviewed textbooks for {course_code} from OpenStax. OpenStax provides high-quality, peer-reviewed, openly licensed textbooks.',
                    'url': f'https://openstax.org/subjects/{subject_lower}',
                    'license': 'CC BY',
                    'author': 'OpenStax',
                    'source': 'OpenStax',
                    'query': course_code
                },
                {
                    'title': f'OER Commons {course_code} Resources',
                    'description': f'Open educational resources for {course_code} from OER Commons. Search for materials by subject, education level, and material type.',
                    'url': f'https://oercommons.org/search?search_source=site&f.search={course_code.replace(" ", "+")}',
                    'license': 'CC BY',
                    'author': 'OER Commons',
                    'source': 'OER Commons',
                    'query': course_code
                },
                {
                    'title': f'MERLOT {course_code} Materials',
                    'description': f'Educational materials for {course_code} from MERLOT. MERLOT provides curated online learning and support materials.',
                    'url': f'https://www.merlot.org/merlot/materials.htm?keywords={course_code.replace(" ", "+")}',
                    'license': 'CC BY',
                    'author': 'MERLOT',
                    'source': 'MERLOT',
                    'query': course_code
                }
            ]
        
        logger.info(f"Created {len(default_resources)} course-specific default suggestions for {course_code}")
        return default_resources
    
    def _generate_summary(self, evaluated_resources: List[Dict]) -> str:
        """Generate summary of evaluation results"""
        if not evaluated_resources:
            return "No OER resources found for this course. The web scrapers may need to be customized for the actual website structures. Check the logs for more details."
        
        summary = f"Found {len(evaluated_resources)} evaluated OER resources.\n\n"
        
        # Count by license status
        open_licensed = sum(1 for r in evaluated_resources 
                          if r.get('license_check', {}).get('has_open_license', False))
        summary += f"Open Licensed Resources: {open_licensed}/{len(evaluated_resources)}\n"
        
        # Average quality score
        avg_score = sum(r.get('rubric_evaluation', {}).get('overall_score', 0) 
                       for r in evaluated_resources) / len(evaluated_resources)
        summary += f"Average Quality Score: {avg_score:.1f}/5.0\n\n"
        
        # Top resources
        summary += "Top Recommended Resources:\n"
        for i, resource in enumerate(evaluated_resources[:5], 1):
            title = resource.get('resource', {}).get('title', 'Unknown')
            score = resource.get('rubric_evaluation', {}).get('overall_score', 0)
            summary += f"{i}. {title} (Score: {score:.1f}/5.0)\n"
        
        return summary
    
    def get_usage_stats(self) -> Dict:
        """Get usage statistics"""
        return self.logger.get_usage_stats()
