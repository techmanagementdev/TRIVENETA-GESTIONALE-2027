# PostGIS Setup (Optional)

PostGIS is a PostgreSQL extension for geospatial data. It's **optional** - the application works fine without it using latitude/longitude columns instead.

## When to Use PostGIS

- **Use PostGIS if**: You need advanced geospatial queries (distance calculations, spatial joins, complex geometries)
- **Skip PostGIS if**: You just need to store and display coordinates on a map (lat/lng is sufficient)

## Current Setup

The schema is configured to use **latitude/longitude columns** by default (no PostGIS required).

## Installing PostGIS (Optional)

### macOS (Homebrew)

```bash
brew install postgis
```

Then in PostgreSQL:
```sql
CREATE EXTENSION postgis;
```

### Linux (Ubuntu/Debian)

```bash
sudo apt-get install postgresql-15-postgis-3
```

Then in PostgreSQL:
```sql
CREATE EXTENSION postgis;
```

### Using PostGIS in Schema

If you install PostGIS, you can:

1. **Uncomment PostGIS extension** in `schema.sql`:
   ```sql
   CREATE EXTENSION IF NOT EXISTS "postgis";
   ```

2. **Update table definitions** to use POINT instead of lat/lng:
   ```sql
   -- Change from:
   latitude NUMERIC(10, 8),
   longitude NUMERIC(11, 8),
   
   -- To:
   location POINT,
   ```

3. **Update indexes**:
   ```sql
   -- Use PostGIS GIST index:
   CREATE INDEX idx_properties_location ON properties USING GIST(location);
   ```

4. **Update Python models** to use Geometry:
   ```python
   from geoalchemy2 import Geometry
   location = Column(Geometry('POINT', srid=4326))
   ```

## Current Default (No PostGIS)

The current schema uses simple lat/lng columns which work perfectly for:
- Storing coordinates
- Displaying on maps
- Basic distance calculations (using Haversine formula in application code)

This is simpler and doesn't require any additional extensions!



