# Property Photo Upload Setup with Backblaze B2

## Overview

Property photos are now automatically compressed and uploaded to Backblaze B2 storage, similar to the billquantai feedback server implementation. Photos are stored in a folder structure that allows the billquantai site planner to prefetch them using a query parameter.

## Features

- **Automatic Compression**: Photos are resized to max 1920x1920px and compressed to 85% JPEG quality
- **Backblaze B2 Storage**: Photos are stored in Backblaze B2 instead of local filesystem
- **Site Planner Integration**: Each property gets a `billquant_site_visit_id` that links to the billquantai site planner
- **Folder Structure**: Photos are stored as `properties/{property_id}/timestamp_uuid_filename.jpg`

## Backend Setup

### 1. Install Dependencies

```bash
cd backend
pip install -r requirements.txt
```

This installs:
- `pillow` - Image processing (resize/compress)
- `boto3` - S3-compatible client for Backblaze B2
- `b2sdk` - Native Backblaze B2 SDK (more reliable)

### 2. Configure Backblaze B2

1. Create a Backblaze B2 account and bucket
2. Create an Application Key with read/write permissions
3. Set environment variables in `.env`:

```bash
B2_APPLICATION_KEY_ID=your_key_id
B2_APPLICATION_KEY=your_application_key
B2_BUCKET_NAME=edilmanager-properties  # Your actual bucket name
B2_ENDPOINT_URL=https://s3.eu-central-003.backblazeb2.com  # Match your bucket's region
B2_USE_SIGNED_URLS=true  # Recommended: use signed URLs for private bucket
B2_PUBLIC_URL=https://your-cdn-url.com  # Optional: only if using public bucket + CDN
```

**Important**: 
- The `B2_BUCKET_NAME` must match the exact name of your bucket in Backblaze
- The `B2_ENDPOINT_URL` should match your bucket's region (check in Backblaze dashboard)
- Common regions:
  - US West: `https://s3.us-west-002.backblazeb2.com`
  - EU Central: `https://s3.eu-central-003.backblazeb2.com`
  - US East: `https://s3.us-east-005.backblazeb2.com`

### 3. Bucket Configuration

#### Option A: Private Bucket (Recommended - More Secure)
1. Keep bucket **private** (default)
2. Set `B2_USE_SIGNED_URLS=true`
3. System will generate signed URLs (valid for 1 year)
4. Photos are only accessible via signed URLs

#### Option B: Public Bucket
1. In Backblaze B2 dashboard, enable "Public Bucket"
2. Set `B2_USE_SIGNED_URLS=false`
3. Photos will be publicly accessible
4. Optionally set `B2_PUBLIC_URL` if using CDN

### 4. Run Database Migration

Run the migration to add the `billquant_site_visit_id` column:

```bash
psql -d your_database -f database/migration_add_billquant_site_visit_id.sql
```

Or manually:

```sql
ALTER TABLE properties 
ADD COLUMN IF NOT EXISTS billquant_site_visit_id VARCHAR(255);

CREATE INDEX IF NOT EXISTS idx_properties_billquant_site_visit_id 
ON properties(billquant_site_visit_id);
```

## API Endpoints

### Upload Property Photo

```
POST /api/real-estate/properties/{property_id}/photos
Content-Type: multipart/form-data

Body:
- file: (binary image file)
```

Response:
```json
{
  "id": "uuid",
  "file_path": "https://...",
  "url": "https://...",
  "billquant_site_visit_id": "property-uuid"
}
```

## Image Processing

Photos are automatically:
- **Resized**: Max 1920x1920px (maintains aspect ratio)
- **Compressed**: 85% JPEG quality
- **Converted**: All formats → JPEG (RGB)
- **Optimized**: File size reduced for bandwidth savings

## Site Planner Integration

### How It Works

1. When a photo is uploaded for a property, the system:
   - Compresses and uploads to Backblaze B2 in folder `properties/{property_id}/`
   - Sets `billquant_site_visit_id` to the property ID (if not already set)
   - Stores the Backblaze URL in the database

2. The property detail page shows a "Site Planner" button that links to:
   ```
   https://billquant-ai.onrender.com/?query={billquant_site_visit_id}
   ```

3. The billquantai site planner can use the `query` parameter to:
   - Prefetch photos from the Backblaze bucket folder `properties/{query}/`
   - Display them in the "one area" section
   - Start a new site visit with those photos

### Frontend Display

The PropertyDetail component now shows:
- A "Site Planner" button next to the "Foto" label (if `billquant_site_visit_id` exists)
- Clicking it opens the billquantai site planner in a new tab with the query parameter

## Troubleshooting

### Error: "B2_APPLICATION_KEY_ID and B2_APPLICATION_KEY must be set"
- Check your `.env` file has the correct variables
- Restart the server after updating `.env`

### Error: "Seed signature is invalid" or "UnauthorizedAccess"
- **Most Common Causes**:
  1. **Endpoint URL doesn't match bucket region** (most common for "Seed signature is invalid")
  2. **Application Key doesn't have permission to access the bucket**
  3. **Incorrect credentials**

- **Solution 1: Fix Endpoint URL**:
  1. Go to Backblaze B2 Dashboard → Buckets → Your Bucket
  2. Check the "S3 Compatible API" section
  3. Copy the exact endpoint URL
  4. Update your `.env` file with the correct `B2_ENDPOINT_URL`
  5. Restart your server

- **Solution 2: Fix Application Key Permissions**:
  1. Go to Backblaze B2 Dashboard → App Keys
  2. Edit your Application Key
  3. Under "Allow access to Bucket(s)", select your bucket
  4. Ensure the key has these capabilities:
     - ✅ `listFiles`
     - ✅ `readFiles`
     - ✅ `shareFiles` (if using signed URLs)
     - ✅ `writeFiles` (required for uploads)
  5. Save and restart server

### Photos not displaying / 401 Unauthorized / 403 Forbidden errors
- **CRITICAL - CORS Configuration Required**: 
  - **This is the #1 cause of 403/401 errors with presigned URLs**
  - Even with signed URLs, you MUST configure CORS on your Backblaze B2 bucket for browser access
  - Go to Backblaze B2 Dashboard → Buckets → Your Bucket → Settings → CORS Rules
  - Click "Add CORS Rule" or "Edit CORS Rules"
  - Set:
    - **Allowed Origins**: `*` (for testing) or your specific domain(s)
    - **Allowed Operations**: `GET`, `HEAD`
    - **Allowed Headers**: `*`
  - Save the configuration and **wait 2-5 minutes** for it to propagate
  - **See `BACKBLAZE_403_FIX.md` for detailed step-by-step instructions**
  - **If 401/403 errors persist after CORS configuration:**
    - The backend now generates fresh signed URLs when returning photos
    - Check that `B2_USE_SIGNED_URLS=true` is set in your `.env`
    - Verify your `B2_APPLICATION_KEY` has `readFiles` and `shareFiles` capabilities
    - Check browser console for specific error messages
    - Try refreshing the page - fresh signed URLs are generated on each request

## Code Structure

### Backend Files

- `backend/app/utils/photo_upload.py` - Photo compression and Backblaze upload utility
- `backend/app/routers/real_estate.py` - Updated `upload_property_photo` endpoint
- `backend/app/models/property.py` - Added `billquant_site_visit_id` field

### Frontend Files

- `frontend/real-estate/components/PropertyDetail.tsx` - Added Site Planner link button

### Database Migration

- `database/migration_add_billquant_site_visit_id.sql` - Adds `billquant_site_visit_id` column

## Testing

1. Start the backend server:
   ```bash
   cd backend
   uvicorn app.main:app --reload
   ```

2. Upload a property photo via the frontend or API

3. Check Backblaze B2 bucket for uploaded files in `properties/{property_id}/`

4. Verify the Site Planner link appears in PropertyDetail component

5. Click the link to verify it opens billquantai site planner with the correct query parameter
