"""
Phone number validation and SMS verification service
Uses open-source phonenumbers library for validation
"""

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat
import random
import string
from datetime import datetime, timedelta
from typing import Optional, Tuple
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

class PhoneService:
    """Service for phone number validation and SMS verification"""
    
    @staticmethod
    def validate_phone(phone: str, default_region: Optional[str] = None) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Validate phone number using Google's libphonenumber
        
        Returns:
            (is_valid, formatted_number, error_message)
        """
        try:
            # Parse the phone number
            parsed_number = phonenumbers.parse(phone, default_region)
            
            # Check if it's a valid number
            is_valid = phonenumbers.is_valid_number(parsed_number)
            
            if not is_valid:
                return False, None, "Invalid phone number"
            
            # Format in E.164 format (international format with +)
            formatted = phonenumbers.format_number(parsed_number, PhoneNumberFormat.E164)
            
            return True, formatted, None
            
        except NumberParseException as e:
            return False, None, f"Invalid phone number format: {str(e)}"
        except Exception as e:
            logger.error(f"Error validating phone number: {e}")
            return False, None, "Error validating phone number"
    
    @staticmethod
    def generate_verification_code(length: int = 6) -> str:
        """Generate a random numeric verification code"""
        return ''.join(random.choices(string.digits, k=length))
    
    @staticmethod
    def send_sms(phone: str, message: str) -> bool:
        """
        Send SMS message
        
        Options:
        1. Twilio (free tier available) - set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN
        2. Mock mode for development - set SMS_MOCK_MODE=true
        3. Other providers can be added here
        
        Returns:
            bool: True if sent successfully, False otherwise
        """
        # Mock mode for development (no actual SMS sent)
        if getattr(settings, 'SMS_MOCK_MODE', 'false').lower() == 'true':
            logger.info(f"[MOCK SMS] To: {phone}, Message: {message}")
            return True
        
        # Twilio integration
        twilio_account_sid = getattr(settings, 'TWILIO_ACCOUNT_SID', None)
        twilio_auth_token = getattr(settings, 'TWILIO_AUTH_TOKEN', None)
        twilio_from_number = getattr(settings, 'TWILIO_FROM_NUMBER', None)
        
        if twilio_account_sid and twilio_auth_token:
            try:
                from twilio.rest import Client
                
                client = Client(twilio_account_sid, twilio_auth_token)
                
                message = client.messages.create(
                    body=message,
                    from_=twilio_from_number or twilio_account_sid,  # Use account SID if no from number
                    to=phone
                )
                
                logger.info(f"SMS sent successfully to {phone}, SID: {message.sid}")
                return True
                
            except Exception as e:
                logger.error(f"Error sending SMS via Twilio: {e}")
                return False
        
        # If no SMS provider configured, log and return False
        logger.warning("No SMS provider configured. Set SMS_MOCK_MODE=true for development or configure Twilio.")
        return False
    
    @staticmethod
    def send_verification_code(phone: str) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Validate phone and send verification code
        
        Returns:
            (success, code, error_message)
        """
        # Validate phone number
        is_valid, formatted_phone, error = PhoneService.validate_phone(phone)
        if not is_valid:
            return False, None, error
        
        # Generate verification code
        code = PhoneService.generate_verification_code()
        
        # Send SMS
        message = f"Your OSINT DB verification code is: {code}. Valid for 10 minutes."
        sent = PhoneService.send_sms(formatted_phone, message)
        
        if not sent:
            return False, None, "Failed to send verification code. Please check SMS configuration."
        
        return True, code, None

