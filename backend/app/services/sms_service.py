"""
SMS Service for phone verification
Supports multiple providers: Twilio, AWS SNS, or custom
"""

import phonenumbers
from phonenumbers import NumberParseException
from typing import Optional
import random
import string
from datetime import datetime, timedelta
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

class SMSService:
    """SMS service for sending verification codes"""
    
    def __init__(self):
        self.twilio_account_sid = getattr(settings, 'TWILIO_ACCOUNT_SID', '')
        self.twilio_auth_token = getattr(settings, 'TWILIO_AUTH_TOKEN', '')
        self.twilio_phone_number = getattr(settings, 'TWILIO_PHONE_NUMBER', '')
        self.sms_provider = getattr(settings, 'SMS_PROVIDER', 'twilio')  # twilio, aws_sns, custom
        
    def validate_phone_number(self, phone: str) -> tuple[bool, Optional[str], Optional[str]]:
        """
        Validate phone number format
        Returns: (is_valid, normalized_phone, error_message)
        """
        try:
            # Parse phone number (supports international format)
            parsed = phonenumbers.parse(phone, None)
            
            # Check if valid
            if not phonenumbers.is_valid_number(parsed):
                return False, None, "Invalid phone number format"
            
            # Normalize to E.164 format (e.g., +1234567890)
            normalized = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
            
            return True, normalized, None
            
        except NumberParseException as e:
            return False, None, f"Invalid phone number: {str(e)}"
    
    def generate_verification_code(self, length: int = 6) -> str:
        """Generate a random verification code"""
        return ''.join(random.choices(string.digits, k=length))
    
    async def send_verification_code(self, phone: str, code: str) -> tuple[bool, Optional[str]]:
        """
        Send verification code via SMS
        Returns: (success, error_message)
        """
        # Validate phone number first
        is_valid, normalized_phone, error = self.validate_phone_number(phone)
        if not is_valid:
            return False, error
        
        # Use normalized phone for sending
        phone_to_use = normalized_phone or phone
        
        try:
            if self.sms_provider == 'twilio':
                return await self._send_via_twilio(phone_to_use, code)
            elif self.sms_provider == 'aws_sns':
                return await self._send_via_aws_sns(phone_to_use, code)
            elif self.sms_provider == 'custom':
                return await self._send_via_custom(phone_to_use, code)
            else:
                # Development mode - just log the code
                logger.warning(f"[DEV MODE] Verification code for {phone_to_use}: {code}")
                logger.warning("Set SMS_PROVIDER and credentials in .env to send real SMS")
                return True, None
                
        except Exception as e:
            logger.error(f"Failed to send SMS: {e}")
            return False, f"Failed to send verification code: {str(e)}"
    
    async def _send_via_twilio(self, phone: str, code: str) -> tuple[bool, Optional[str]]:
        """Send SMS via Twilio"""
        if not self.twilio_account_sid or not self.twilio_auth_token:
            logger.warning("Twilio credentials not configured. Using dev mode.")
            logger.warning(f"[DEV] Code for {phone}: {code}")
            return True, None
        
        try:
            from twilio.rest import Client as TwilioClient
            
            client = TwilioClient(self.twilio_account_sid, self.twilio_auth_token)
            
            message = client.messages.create(
                body=f"Your OSINT DB verification code is: {code}. Valid for 10 minutes.",
                from_=self.twilio_phone_number,
                to=phone
            )
            
            logger.info(f"SMS sent via Twilio to {phone}, SID: {message.sid}")
            return True, None
            
        except Exception as e:
            logger.error(f"Twilio error: {e}")
            return False, f"Failed to send SMS via Twilio: {str(e)}"
    
    async def _send_via_aws_sns(self, phone: str, code: str) -> tuple[bool, Optional[str]]:
        """Send SMS via AWS SNS"""
        # TODO: Implement AWS SNS integration
        logger.warning("AWS SNS not yet implemented")
        return False, "AWS SNS not yet implemented"
    
    async def _send_via_custom(self, phone: str, code: str) -> tuple[bool, Optional[str]]:
        """Send SMS via custom provider"""
        # TODO: Implement custom SMS provider
        logger.warning("Custom SMS provider not yet implemented")
        return False, "Custom SMS provider not yet implemented"

# Global instance
sms_service = SMSService()

