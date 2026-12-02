"""
Diagnostic utility for Backblaze B2 configuration
Helps troubleshoot 403 errors and CORS issues
"""
import os
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

B2_APPLICATION_KEY_ID = os.getenv("B2_APPLICATION_KEY_ID")
B2_APPLICATION_KEY = os.getenv("B2_APPLICATION_KEY")
B2_BUCKET_NAME = os.getenv("B2_BUCKET_NAME", "edilmanager-properties")
B2_ENDPOINT_URL = os.getenv("B2_ENDPOINT_URL", "https://s3.eu-central-003.backblazeb2.com")
B2_USE_SIGNED_URLS = os.getenv("B2_USE_SIGNED_URLS", "true").lower() == "true"

def check_b2_configuration():
    """
    Check Backblaze B2 configuration and return diagnostic information
    """
    diagnostics = {
        "environment_variables": {},
        "connection_test": {},
        "bucket_access": {},
        "recommendations": []
    }
    
    # Check environment variables
    diagnostics["environment_variables"] = {
        "B2_APPLICATION_KEY_ID": "✅ Set" if B2_APPLICATION_KEY_ID else "❌ Missing",
        "B2_APPLICATION_KEY": "✅ Set" if B2_APPLICATION_KEY else "❌ Missing",
        "B2_BUCKET_NAME": B2_BUCKET_NAME,
        "B2_ENDPOINT_URL": B2_ENDPOINT_URL,
        "B2_USE_SIGNED_URLS": B2_USE_SIGNED_URLS
    }
    
    if not B2_APPLICATION_KEY_ID or not B2_APPLICATION_KEY:
        diagnostics["recommendations"].append("Set B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY in your .env file")
        return diagnostics
    
    # Test connection
    try:
        region_match = None
        if 'backblazeb2.com' in B2_ENDPOINT_URL:
            parts = B2_ENDPOINT_URL.replace('https://', '').replace('http://', '').split('.')
            if len(parts) >= 2 and parts[0] == 's3':
                region_match = parts[1]
        
        s3_config = Config(
            signature_version='s3v4',
            s3={'addressing_style': 'virtual'}
        )
        
        client_kwargs = {
            'service_name': 's3',
            'endpoint_url': B2_ENDPOINT_URL,
            'aws_access_key_id': B2_APPLICATION_KEY_ID,
            'aws_secret_access_key': B2_APPLICATION_KEY,
            'config': s3_config
        }
        
        if region_match:
            client_kwargs['region_name'] = region_match
        
        s3_client = boto3.client(**client_kwargs)
        
        # Test bucket access and try to get ACL info
        try:
            response = s3_client.head_bucket(Bucket=B2_BUCKET_NAME)
            diagnostics["bucket_access"] = {
                "status": "✅ Accessible",
                "bucket_name": B2_BUCKET_NAME
            }
            
            # Try to get bucket ACL (may not work with all Application Keys)
            try:
                acl_response = s3_client.get_bucket_acl(Bucket=B2_BUCKET_NAME)
                # Backblaze B2 typically returns 'private' or 'public-read'
                # Check if we can determine the ACL from the response
                diagnostics["bucket_access"]["acl_info"] = "ACL check attempted (may require specific permissions)"
            except ClientError as acl_error:
                # ACL check might fail - that's okay, it's not critical
                diagnostics["bucket_access"]["acl_info"] = f"Could not check ACL: {acl_error.response.get('Error', {}).get('Code', 'Unknown')}"
            except Exception:
                pass
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            diagnostics["bucket_access"] = {
                "status": f"❌ Error: {error_code}",
                "error": str(e),
                "bucket_name": B2_BUCKET_NAME
            }
            diagnostics["recommendations"].append(f"Bucket access failed: {error_code}. Check Application Key permissions.")
        
        # Test listing objects
        try:
            response = s3_client.list_objects_v2(Bucket=B2_BUCKET_NAME, MaxKeys=1)
            diagnostics["connection_test"] = {
                "status": "✅ Connected",
                "can_list": "✅ Yes"
            }
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            diagnostics["connection_test"] = {
                "status": f"❌ Error: {error_code}",
                "can_list": "❌ No",
                "error": str(e)
            }
            diagnostics["recommendations"].append(f"Cannot list objects: {error_code}. Check Application Key has 'listFiles' permission.")
        
        # Test presigned URL generation
        try:
            test_key = "test-presigned-url.txt"
            presigned_url = s3_client.generate_presigned_url(
                'get_object',
                Params={'Bucket': B2_BUCKET_NAME, 'Key': test_key},
                ExpiresIn=3600
            )
            diagnostics["presigned_url_test"] = {
                "status": "✅ Can generate presigned URLs",
                "sample_url_format": presigned_url.split('?')[0] + "?[signature]",
                "full_sample_url": presigned_url
            }
            
            # Test if we can actually access the presigned URL (if test file exists)
            # This helps verify CORS/permissions
            import urllib.request
            try:
                req = urllib.request.Request(presigned_url)
                req.add_header('User-Agent', 'Mozilla/5.0')
                with urllib.request.urlopen(req, timeout=5) as response:
                    diagnostics["presigned_url_test"]["curl_test"] = f"✅ URL accessible (HTTP {response.code})"
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    diagnostics["presigned_url_test"]["curl_test"] = f"❌ 403 Forbidden - Check Application Key permissions and bucket ACL"
                    diagnostics["recommendations"].append("Presigned URL returns 403. Verify Application Key has 'shareFiles' and 'readFiles' capabilities, and bucket ACL is set correctly.")
                elif e.code == 404:
                    diagnostics["presigned_url_test"]["curl_test"] = "⚠️ 404 Not Found (test file doesn't exist, but URL format is valid)"
                else:
                    diagnostics["presigned_url_test"]["curl_test"] = f"⚠️ HTTP {e.code} - {str(e)}"
            except Exception as e:
                diagnostics["presigned_url_test"]["curl_test"] = f"⚠️ Could not test URL: {str(e)}"
            
            # Try to find and test an actual uploaded file
            try:
                # List files in properties folder to find a real file to test
                response = s3_client.list_objects_v2(
                    Bucket=B2_BUCKET_NAME,
                    Prefix="properties/",
                    MaxKeys=1
                )
                if 'Contents' in response and len(response['Contents']) > 0:
                    actual_file_key = response['Contents'][0]['Key']
                    actual_presigned_url = s3_client.generate_presigned_url(
                        'get_object',
                        Params={'Bucket': B2_BUCKET_NAME, 'Key': actual_file_key},
                        ExpiresIn=3600
                    )
                    
                    # Test the actual file's presigned URL
                    try:
                        req = urllib.request.Request(actual_presigned_url)
                        req.add_header('User-Agent', 'Mozilla/5.0')
                        with urllib.request.urlopen(req, timeout=5) as response:
                            diagnostics["actual_file_test"] = {
                                "status": "✅ Actual file accessible via presigned URL",
                                "file_key": actual_file_key,
                                "http_code": response.code
                            }
                    except urllib.error.HTTPError as e:
                        diagnostics["actual_file_test"] = {
                            "status": f"❌ Actual file returns HTTP {e.code}",
                            "file_key": actual_file_key,
                            "error": str(e),
                            "presigned_url_sample": actual_presigned_url.split('?')[0] + "?[signature]"
                        }
                        if e.code == 403:
                            diagnostics["recommendations"].append(
                                f"CRITICAL: Actual uploaded file returns 403. This confirms a permissions issue.\n"
                                f"  1. Verify Application Key has 'shareFiles' AND 'readFiles' capabilities\n"
                                f"  2. Check bucket ACL in Backblaze dashboard (should be 'private' for presigned URLs)\n"
                                f"  3. Try creating a NEW Application Key with all required permissions\n"
                                f"  4. Verify you're using the SAME Application Key for upload and presigned URL generation"
                            )
                    except Exception as e:
                        diagnostics["actual_file_test"] = {
                            "status": f"⚠️ Could not test actual file: {str(e)}",
                            "file_key": actual_file_key
                        }
                else:
                    diagnostics["actual_file_test"] = {
                        "status": "⚠️ No files found in bucket to test"
                    }
            except Exception as e:
                diagnostics["actual_file_test"] = {
                    "status": f"⚠️ Could not list files for testing: {str(e)}"
                }
        except Exception as e:
            diagnostics["presigned_url_test"] = {
                "status": f"❌ Error: {str(e)}"
            }
            diagnostics["recommendations"].append("Cannot generate presigned URLs. Check Application Key has 'shareFiles' permission.")
        
    except Exception as e:
        diagnostics["connection_test"] = {
            "status": f"❌ Connection failed: {str(e)}"
        }
        diagnostics["recommendations"].append(f"Connection test failed: {str(e)}")
    
    # Add recommendations
    if B2_USE_SIGNED_URLS:
        diagnostics["recommendations"].append(
            "⚠️ CRITICAL: For 403 Forbidden errors, check:\n"
            "   1. **Bucket ACL**: Go to Backblaze Dashboard → Buckets → Your Bucket → Settings\n"
            "      - Should be 'private' (presigned URLs work with private buckets)\n"
            "      - Or 'public-read' if you want public access\n"
            "   2. **Application Key Permissions**: Must have:\n"
            "      - readFiles (required for presigned URLs)\n"
            "      - shareFiles (required for generating presigned URLs)\n"
            "      - listFiles (for listing)\n"
            "      - writeFiles (for uploading)\n"
            "   3. **CORS Configuration**: For browser access:\n"
            "      - Go to Bucket → Settings → CORS Rules\n"
            "      - Add rule: Origins=*, Operations=GET,HEAD, Headers=*\n"
            "      - Save and wait 5-10 minutes\n"
            "   See BACKBLAZE_403_FIX.md for detailed instructions"
        )
    
    # Add Application Key permissions recommendation
    diagnostics["recommendations"].append(
        "Verify your Application Key has these capabilities:\n"
        "   - readFiles (required for presigned URLs)\n"
        "   - listFiles (required for listing photos)\n"
        "   - writeFiles (required for uploading)\n"
        "   - shareFiles (required for generating presigned URLs)"
    )
    
    return diagnostics
