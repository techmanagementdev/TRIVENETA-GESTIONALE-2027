# Anonymous Biometric Registration Guide

## ✅ Implementation Complete

You can now register users **fully anonymously** using biometric authentication (fingerprint, face ID, or device PIN) without requiring any email, phone, or personal information.

## How It Works

### For Users

1. **Registration:**
   - Go to login page
   - Click "Register Anonymously with Biometrics"
   - Optionally enter a device name
   - Browser prompts for biometric (fingerprint/face/PIN)
   - Account is created instantly - no email needed!

2. **Login:**
   - Go to login page
   - Click "Login with Biometrics"
   - Browser prompts for biometric
   - You're logged in!

### Technical Details

- **Device ID**: Each device gets a unique anonymous ID stored in localStorage
- **Biometric Data**: Never leaves your device (stays on device hardware)
- **Public-Key Cryptography**: Uses WebAuthn standard for security
- **No Personal Data**: Users table allows NULL email and password_hash

## Setup Steps

### 1. Install WebAuthn Library

```bash
cd backend
source venv/bin/activate
pip install webauthn>=2.1.1
```

### 2. Update Database Schema

Run the biometric schema migration on your cloud database:

```bash
# Option 1: Using psql
psql -U <your_user> -d <your_database> -f database/biometric_schema.sql

# Option 2: Copy SQL and run in your database admin tool
# Open database/biometric_schema.sql and execute it
```

This will:
- Make `email` and `password_hash` nullable in users table
- Add `is_anonymous`, `device_id`, `biometric_enabled` columns
- Create `webauthn_credentials` table
- Create `webauthn_challenges` table

### 3. Update Backend Configuration (Production)

In `backend/app/routers/biometric.py`, update:

```python
RP_ID = "yourdomain.com"  # Your actual domain
ORIGIN = "https://yourdomain.com"  # Your frontend URL
```

### 4. Restart Backend

The biometric endpoints are now available and will work with your cloud database.

## Features

✅ **Fully Anonymous** - No email, phone, or personal info required  
✅ **Biometric Security** - Uses device fingerprint/face/PIN  
✅ **Privacy-First** - Biometric data never transmitted  
✅ **Device-Based** - Each device = one anonymous account  
✅ **Secure** - WebAuthn standard with public-key crypto  
✅ **Works with Cloud DB** - No special setup needed  

## User Experience

### Registration Flow
1. User clicks "Register Anonymously with Biometrics"
2. System generates unique device ID
3. Browser prompts: "Use your fingerprint to continue"
4. User authenticates
5. Account created instantly
6. User is logged in automatically

### Login Flow
1. User clicks "Login with Biometrics"  
2. Browser prompts: "Use your fingerprint to continue"
3. User authenticates
4. User is logged in

## Browser Support

Works on:
- ✅ Chrome/Edge (Windows, macOS, Android)
- ✅ Safari (macOS, iOS) 
- ✅ Firefox (Windows, macOS, Android)

**Requirements:**
- HTTPS (or localhost for development)
- Device with biometric sensor or PIN

## Privacy & Security

- **No Personal Data**: Anonymous users have no email, phone, or name
- **Biometric on Device**: All biometric processing happens on device hardware
- **Public-Key Crypto**: Uses industry-standard WebAuthn
- **Challenge-Response**: Prevents replay attacks
- **Device Isolation**: Each device has separate anonymous account

## Troubleshooting

### "Biometric authentication is not supported"
- Ensure HTTPS (or localhost)
- Check browser compatibility
- Verify device has biometric capability

### "Device ID not found" (on login)
- User needs to register first
- Check localStorage for 'device_id'
- Clear localStorage and re-register if needed

### Database errors
- Make sure you ran `biometric_schema.sql`
- Check that `email` and `password_hash` are nullable
- Verify `webauthn_credentials` and `webauthn_challenges` tables exist

## Production Checklist

- [ ] Install `webauthn` library: `pip install webauthn>=2.1.1`
- [ ] Run `database/biometric_schema.sql` on production database
- [ ] Update `RP_ID` and `ORIGIN` in `backend/app/routers/biometric.py`
- [ ] Test registration on actual device with biometrics
- [ ] Test login flow
- [ ] Ensure HTTPS is configured (required for WebAuthn)

## API Endpoints

- `POST /api/biometric/register/start` - Start anonymous registration
- `POST /api/biometric/register/complete` - Complete registration with credential
- `POST /api/biometric/login/start` - Start biometric login
- `POST /api/biometric/login/complete` - Complete login with credential

All endpoints work with your cloud database - no special configuration needed!











