"""
Flask Web Application for OER AI Agent
Provides web interface for faculty to search for OER resources
"""
from flask import Flask, render_template, request, jsonify
import logging
import os
from oer_agent import OERAgent
from config import Config

app = Flask(__name__)
app.config.from_object(Config)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize agent
agent = None

def get_agent():
    """Get or create OER agent instance"""
    global agent
    # Always create a fresh agent to avoid caching issues
    try:
        agent = OERAgent()
        logger.info("Created new OER Agent instance")
    except Exception as e:
        logger.error(f"Failed to initialize OER Agent: {e}")
        raise
    return agent

@app.route('/')
def index():
    """Home page"""
    return render_template('index.html')

@app.route('/api/search', methods=['POST'])
def search_oer():
    """API endpoint for OER search"""
    try:
        data = request.get_json()
        course_code = data.get('course_code', '').strip().upper()
        term = data.get('term', '').strip()
        
        if not course_code:
            return jsonify({'error': 'Course code is required'}), 400
        
        logger.info(f"Search request for course: {course_code}, term: {term or 'any'}")
        
        # Log cache status before search
        oer_agent = get_agent()
        cache_size = len(oer_agent.alg_scraper.query_cache)
        logger.info(f"ALG scraper cache size before search: {cache_size}")
        
        results = oer_agent.find_oer_for_course(course_code, term)
        
        # Debug logging
        evaluated_count = len(results.get('evaluated_resources', []))
        resources_found = results.get('resources_found', 0)
        cache_size_after = len(oer_agent.alg_scraper.query_cache)
        logger.info(f"API Response - Resources found: {resources_found}, Evaluated: {evaluated_count}, Cache size: {cache_size_after}")
        logger.info(f"Results keys: {list(results.keys())}")
        
        # Ensure evaluated_resources is always a list
        if 'evaluated_resources' not in results:
            logger.warning("evaluated_resources key missing! Adding empty list.")
            results['evaluated_resources'] = []
        elif not isinstance(results['evaluated_resources'], list):
            logger.warning(f"evaluated_resources is not a list! Type: {type(results['evaluated_resources'])}")
            results['evaluated_resources'] = []
        
        # CRITICAL: If we have resources_found but no evaluated_resources, something went wrong
        if resources_found > 0 and evaluated_count == 0:
            logger.error(f"PROBLEM: Found {resources_found} resources but 0 evaluated! Creating emergency fallback.")
            # Try to get default suggestions as emergency fallback
            try:
                default_resources = oer_agent._get_default_suggestions(course_code)
                logger.info(f"Using {len(default_resources)} default suggestions as emergency fallback")
                # Quick evaluation
                for resource in default_resources[:5]:
                    try:
                        rubric_eval = oer_agent.rubric_evaluator.evaluate(resource, {})
                        license_check = oer_agent.license_checker.check_license(resource)
                        results['evaluated_resources'].append({
                            'resource': resource,
                            'relevance_explanation': f'Emergency fallback resource for {course_code}',
                            'llm_evaluation': {},
                            'rubric_evaluation': rubric_eval,
                            'license_check': license_check,
                            'integration_guidance': oer_agent._generate_integration_guidance(resource, rubric_eval, license_check)
                        })
                    except Exception as e:
                        logger.error(f"Error in emergency fallback evaluation: {e}")
                evaluated_count = len(results['evaluated_resources'])
                logger.info(f"Emergency fallback created {evaluated_count} resources")
            except Exception as e:
                logger.error(f"Emergency fallback also failed: {e}", exc_info=True)
        
        # FINAL GUARANTEE: Always ensure we have at least some resources
        if len(results.get('evaluated_resources', [])) == 0:
            logger.warning("FINAL FALLBACK: No resources at all. Creating default suggestions.")
            try:
                default_resources = oer_agent._get_default_suggestions(course_code)
                for resource in default_resources[:3]:
                    try:
                        rubric_eval = oer_agent.rubric_evaluator.evaluate(resource, {})
                        license_check = oer_agent.license_checker.check_license(resource)
                        results['evaluated_resources'].append({
                            'resource': resource,
                            'relevance_explanation': f'Default OER suggestion for {course_code}',
                            'llm_evaluation': {},
                            'rubric_evaluation': rubric_eval,
                            'license_check': license_check,
                            'integration_guidance': oer_agent._generate_integration_guidance(resource, rubric_eval, license_check)
                        })
                    except:
                        pass
                evaluated_count = len(results['evaluated_resources'])
                logger.info(f"Final fallback created {evaluated_count} resources")
            except Exception as e:
                logger.error(f"Final fallback failed: {e}")
        
        # Verify we can serialize
        try:
            import json
            json_str = json.dumps(results, default=str, ensure_ascii=False)
            logger.info(f"JSON serialization successful. Length: {len(json_str)}, Evaluated resources in JSON: {json_str.count('evaluated_resources')}")
        except Exception as e:
            logger.error(f"JSON serialization failed: {e}", exc_info=True)
        
        # Log first resource if exists
        if evaluated_count > 0:
            first_resource = results['evaluated_resources'][0]
            logger.info(f"First resource title: {first_resource.get('resource', {}).get('title', 'N/A')}")
            logger.info(f"First resource keys: {list(first_resource.keys())}")
        else:
            logger.warning("WARNING: Returning 0 evaluated_resources to frontend!")
        
        # CRITICAL: Double-check before sending
        final_evaluated_count = len(results.get('evaluated_resources', []))
        logger.info(f"BEFORE jsonify: {final_evaluated_count} evaluated_resources in results dict")
        
        # Ensure evaluated_resources exists and is a list
        if 'evaluated_resources' not in results:
            logger.error("CRITICAL: evaluated_resources key missing in results!")
            results['evaluated_resources'] = []
        elif not isinstance(results['evaluated_resources'], list):
            logger.error(f"CRITICAL: evaluated_resources is not a list! Type: {type(results['evaluated_resources'])}")
            results['evaluated_resources'] = list(results['evaluated_resources']) if results['evaluated_resources'] else []
        
        # Create response
        response = jsonify(results)
        
        # Verify response data
        try:
            response_data = response.get_json()
            response_evaluated_count = len(response_data.get('evaluated_resources', []))
            logger.info(f"AFTER jsonify: {response_evaluated_count} evaluated_resources in response")
            if response_evaluated_count != final_evaluated_count:
                logger.error(f"DATA LOST! Had {final_evaluated_count} but response has {response_evaluated_count}")
        except:
            pass
        
        logger.info(f"Sending response with {final_evaluated_count} evaluated_resources")
        return response
    
    except Exception as e:
        logger.error(f"Error in search endpoint: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

@app.route('/api/stats', methods=['GET'])
def get_stats():
    """Get usage statistics"""
    try:
        oer_agent = get_agent()
        stats = oer_agent.get_usage_stats()
        return jsonify(stats)
    except Exception as e:
        logger.error(f"Error getting stats: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

@app.route('/api/courses', methods=['GET'])
def get_required_courses():
    """Get list of required courses for testing"""
    config = Config()
    return jsonify({'courses': config.REQUIRED_COURSES})

@app.route('/api/test-search', methods=['GET', 'POST'])
def test_search():
    """Test endpoint to debug search results"""
    try:
        logger.info("Test search endpoint called")
        oer_agent = get_agent()
        results = oer_agent.find_oer_for_course("ITEC 1001")
        
        evaluated_count = len(results.get('evaluated_resources', []))
        resources_found = results.get('resources_found', 0)
        
        logger.info(f"Test search - Found: {resources_found}, Evaluated: {evaluated_count}")
        
        # Return raw results for debugging
        response_data = {
            'debug': True,
            'status': 'success',
            'resources_found': resources_found,
            'resources_evaluated': results.get('resources_evaluated', 0),
            'evaluated_resources_count': evaluated_count,
            'has_evaluated_resources': 'evaluated_resources' in results,
            'evaluated_resources_is_list': isinstance(results.get('evaluated_resources', []), list),
        }
        
        # Add first resource info if available
        if evaluated_count > 0:
            first_resource = results.get('evaluated_resources', [{}])[0]
            response_data['first_resource_title'] = first_resource.get('resource', {}).get('title', 'N/A')
            response_data['first_resource_url'] = first_resource.get('resource', {}).get('url', 'N/A')
        else:
            response_data['first_resource_title'] = 'N/A'
            response_data['first_resource_url'] = 'N/A'
        
        # Include full results (but this might be large)
        response_data['full_results'] = results
        
        return jsonify(response_data)
    except Exception as e:
        logger.error(f"Error in test search: {e}", exc_info=True)
        return jsonify({'error': str(e), 'debug': True}), 500

@app.route('/api/test', methods=['GET'])
def simple_test():
    """Simple test endpoint"""
    return jsonify({'status': 'ok', 'message': 'Flask is running!'})

@app.route('/api/scraper/cache-stats', methods=['GET'])
def get_cache_stats():
    """Get ALG scraper cache statistics"""
    try:
        oer_agent = get_agent()
        scraper = oer_agent.alg_scraper
        
        stats = {
            'query_cache_size': len(scraper.query_cache),
            'detail_cache_size': len(scraper.detail_cache),
            'total_queries_cached': len(scraper.query_cache),
            'total_details_cached': len(scraper.detail_cache),
        }
        
        logger.info(f"Cache stats: {stats}")
        return jsonify(stats)
    except Exception as e:
        logger.error(f"Error getting cache stats: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

@app.route('/api/scraper/clear-cache', methods=['POST'])
def clear_scraper_cache():
    """Clear ALG scraper caches"""
    try:
        oer_agent = get_agent()
        scraper = oer_agent.alg_scraper
        
        old_query_size = len(scraper.query_cache)
        old_detail_size = len(scraper.detail_cache)
        
        scraper.query_cache.clear()
        scraper.detail_cache.clear()
        
        logger.info(f"Cleared scraper caches: {old_query_size} queries, {old_detail_size} details")
        
        return jsonify({
            'status': 'success',
            'cleared_queries': old_query_size,
            'cleared_details': old_detail_size
        })
    except Exception as e:
        logger.error(f"Error clearing cache: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    # Get port from environment variable (for deployment platforms like Render, Railway)
    port = int(os.environ.get('PORT', Config.PORT))
    app.run(debug=Config.DEBUG, port=port, host='0.0.0.0')
