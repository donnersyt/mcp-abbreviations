import json
from google.cloud import firestore

from config import PROJECT_ID

# --- Configuration ---
# Your GCP Project ID

# The database ID in firestore
DB_ID = "abbreviations"
# The name of the collection we'll create in Firestore
COLLECTION_NAME = "abbreviations"
# Path to your local JSON data
DATA_PATH = "data/abbreviations.json"

# --- Script Logic ---
def seed_data():
    """Reads JSON data and uploads it to a Firestore collection."""
    
    # 1. Initialize the Firestore Client
    # The client will automatically use the credentials configured in your
    # gcloud environment (`gcloud auth application-default login`)
    print(f"Initializing Firestore client for project '{PROJECT_ID}'...")
    db = firestore.Client(project=PROJECT_ID, database=DB_ID)
    
    # 2. Get a reference to the collection
    collection_ref = db.collection(COLLECTION_NAME)
    
    # 3. Read the JSON file
    print(f"Reading data from '{DATA_PATH}'...")
    with open(DATA_PATH, "r") as f:
        abbreviations = json.load(f)
        
    # 4. Loop through the data and upload each item
    print(f"Starting upload to collection '{COLLECTION_NAME}'...")
    batch = db.batch()
    count = 0
    for abbr in abbreviations:
        # Use the abbreviation's 'id' as the document ID in Firestore for easy lookup
        doc_id = abbr.get("id")
        if not doc_id:
            print(f"Skipping entry without 'id': {abbr}")
            continue
            
        doc_ref = collection_ref.document(doc_id)
        batch.set(doc_ref, abbr)
        count += 1
        
        # Firestore batches have a limit of 500 operations.
        # Commit every 400 to be safe.
        if count % 400 == 0:
            print(f"Committing batch of {count} documents...")
            batch.commit()
            batch = db.batch() # Start a new batch

    # Commit any remaining documents in the last batch
    if count % 400 != 0:
      batch.commit()

    print(f"\n✅ Successfully uploaded {count} documents to Firestore.")

if __name__ == "__main__":
    seed_data()