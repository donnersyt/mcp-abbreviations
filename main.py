from typing import List, Optional
import numpy as np
from fastapi import FastAPI
from fastmcp import FastMCP
from pydantic import BaseModel, Field
from google.cloud import firestore

### Import the new, unified client library
from google import genai
from google.genai.types import EmbedContentConfig

from config import PROJECT_ID

# --- 0. Configuration ---
LOCATION = "europe-west4"
EMBEDDING_MODEL_NAME = "gemini-embedding-001" 

# --- 1. Initialize Clients ---
try:
    db = firestore.Client(database="abbreviations")
    print("✅ Vertex AI and Firestore clients initialized successfully")
except Exception as e:
    print(f"❌ Failed to initialize Google Cloud clients: {e}")
    raise

try:
    # The client now automatically uses gcloud credentials via the configuration
    client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)
    
    # Test the connection by creating a sample embedding
    response = client.models.embed_content(
        model=f'{EMBEDDING_MODEL_NAME}',
        contents=["This is a test to confirm the model is working."],
        config=EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT",  # Optional
            output_dimensionality=768,  # Optional

        )
    )
    print(f"✅ Embeddings model '{EMBEDDING_MODEL_NAME}' initialized successfully.")
    print(f"   Vector length: {len(response.embeddings[0].values)}")
except Exception as e:
    print(f"❌ Failed to initialize embeddings model: {e}")
    client = None

# --- 2. Define the Input/Output Schema ---
class AbbreviationSearchInput(BaseModel):
    query: str = Field(..., description="The abbreviation or keyword to search for.")
    status_filter: Optional[str] = Field(None, description="Filter results by status.", json_schema_extra={"enum": ["successful", "pending"]})

class DefinitionSearchInput(BaseModel):
    query: str = Field(..., description="Natural language description to search for (e.g., 'cloud storage service', 'machine learning model')")
    limit: Optional[int] = Field(5, description="Maximum number of results to return", ge=1, le=20)
    status_filter: Optional[str] = Field(None, description="Filter results by status.", json_schema_extra={"enum": ["successful", "pending"]})

class Abbreviation(BaseModel):
    abbreviation: str
    definition: str
    source: str
    status: str

class SemanticResult(BaseModel):
    abbreviation: str
    definition: str
    source: str
    status: str
    similarity_score: float = Field(..., description="Semantic similarity score (0-1, higher is better)")

class AbbreviationSearchOutput(BaseModel):
    results: List[Abbreviation] = Field(..., description="A list of matching abbreviations.")

class DefinitionSearchOutput(BaseModel):
    results: List[SemanticResult] = Field(..., description="A list of semantically similar abbreviations ranked by relevance.")
    query_embedding_created: bool = Field(..., description="Whether a new embedding was created for this query")
    model_used: str = Field(..., description="The embedding model used for this search")

# --- 3. Create FastMCP server and Helper Functions ---
mcp = FastMCP("AbbreviationServer")

def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Calculate cosine similarity between two vectors"""
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))

@mcp.tool()
def search_abbreviations(params: AbbreviationSearchInput) -> AbbreviationSearchOutput:
    """Searches the Firestore database for abbreviations by their exact name."""
    try:
        query_str = params.query
        status_filter = params.status_filter or "successful"
        
        print(f"🔍 Querying Firestore for query='{query_str}' with status_filter='{status_filter}'")

        collection_ref = db.collection("abbreviations")
        firestore_query = collection_ref.where("abbreviation", "==", query_str.upper()).where("status", "==", status_filter)
        docs = list(firestore_query.stream())
                
        found_results = []
        for doc in docs:
            try:
                found_results.append(Abbreviation(**doc.to_dict()))
            except Exception as e:
                print(f"⚠️ Error parsing document {doc.id}: {e}")
                continue
        
        print(f"✅ Found {len(found_results)} matching abbreviations")
        return AbbreviationSearchOutput(results=found_results)
        
    except Exception as e:
        print(f"❌ Error querying Firestore: {e}")
        return AbbreviationSearchOutput(results=[])

@mcp.tool()
def search_by_definition(params: DefinitionSearchInput) -> DefinitionSearchOutput:
    """
    Performs semantic search on abbreviation definitions using Gemini embeddings.
    """
    # Check if model was initialized successfully
    if not client:
        print("❌ Embedding model is not available.")
        return DefinitionSearchOutput(
            results=[],
            query_embedding_created=False,
            model_used="none"
        )
    
    try:
        query_text = params.query
        limit = params.limit or 5
        status_filter = params.status_filter or "successful"
        
        print(f"🔍 Starting semantic search with {EMBEDDING_MODEL_NAME}")
        
        # Create embedding for the search query directly using the new method
        print(f"🔄 Creating embedding for query: '{query_text[:50]}...'")
        response = client.models.embed_content(
            model=f'{EMBEDDING_MODEL_NAME}',
            contents=[query_text],
            config=EmbedContentConfig(
                task_type="RETRIEVAL_DOCUMENT",  # Optional
                output_dimensionality=768,  # Optional
            )
        )
        query_embedding = response.embeddings[0].values
        
        if not query_embedding:
            raise ValueError("Failed to create query embedding.")
            
        print("✅ Query embedding created successfully.")
        query_embedding_np = np.array(query_embedding)
        
        # Get all abbreviations from Firestore
        collection_ref = db.collection("abbreviations")
        docs = list(collection_ref.where("status", "==", status_filter).stream())
        
        if not docs:
            print("⚠️ No documents found in Firestore")
            return DefinitionSearchOutput(
                results=[], 
                query_embedding_created=True,
                model_used=EMBEDDING_MODEL_NAME
            )
        
        results_with_scores = []
        
        # Cache key should be updated for the new model
        cache_key = f'definition_embedding_{EMBEDDING_MODEL_NAME.replace("-", "_")}'
        
        for doc in docs:
            try:
                doc_data = doc.to_dict()
                definition = doc_data.get('definition', '')
                
                if not definition.strip():
                    continue
                
                cached_embedding = doc_data.get(cache_key)
                
                if cached_embedding:
                    definition_embedding = cached_embedding
                else:
                    print(f"🔄 Creating document embedding for: {doc_data.get('abbreviation')}")
                    def_response = client.models.embed_content(
                        model=f'{EMBEDDING_MODEL_NAME}',
                        contents=[definition],
                        config=EmbedContentConfig(
                            task_type="RETRIEVAL_DOCUMENT",  # Optional
                            output_dimensionality=768,  # Optional
                        )
                    )
                    definition_embedding = def_response.embeddings[0].values
                    doc.reference.update({cache_key: definition_embedding})

                # Calculate similarity
                similarity = cosine_similarity(query_embedding_np, np.array(definition_embedding))
                
                results_with_scores.append(SemanticResult(
                    abbreviation=doc_data.get('abbreviation', ''),
                    definition=definition,
                    source=doc_data.get('source', ''),
                    status=doc_data.get('status', ''),
                    similarity_score=similarity
                ))
            except Exception as e:
                print(f"⚠️ Error processing document {doc.id}: {e}")
                continue
        
        results_with_scores.sort(key=lambda x: x.similarity_score, reverse=True)
        top_results = results_with_scores[:limit]
        
        print(f"✅ Found {len(top_results)} semantic matches using {EMBEDDING_MODEL_NAME}")
        for i, result in enumerate(top_results[:3]):
            print(f"   {i+1}. {result.abbreviation} (score: {result.similarity_score:.3f})")
        
        return DefinitionSearchOutput(
            results=top_results,
            query_embedding_created=True,
            model_used=EMBEDDING_MODEL_NAME
        )
        
    except Exception as e:
        print(f"❌ Error in semantic search: {e}")
        return DefinitionSearchOutput(
            results=[],
            query_embedding_created=False,
            model_used=EMBEDDING_MODEL_NAME
        )

# --- 4. FastAPI Integration (Mount MCP into FastAPI) ---
app = FastAPI(
    title="Abbreviation Lookup API with MCP",
    description="An API server with MCP integration for abbreviation lookups using a Vertex AI embedding model",
    version="4.0.0",
)

mcp_app = mcp.http_app(path='/mcp')
app = FastAPI(lifespan=mcp_app.lifespan)
app.mount("/mcp-server", mcp_app)

@app.get("/")
def read_root():
    return {
        "status": "ok",
        "message": "Abbreviation Lookup Server with MCP Integration",
        "mcp_endpoint": "/mcp-server/mcp",
        "embedding_model": EMBEDDING_MODEL_NAME if client else "unavailable",
        "version": "4.0.0"
    }

@app.get("/health")
def health_check():
    try:
        collections = list(db.collections())
        
        embedding_status = "unavailable"
        if client:
            try:
                test_response = client.models.embed_content(
                    model=f'{EMBEDDING_MODEL_NAME}',
                    contents=["health check"],
                    task_type="RETRIEVAL_QUERY",
                    config=EmbedContentConfig(
                        task_type="RETRIEVAL_DOCUMENT",  # Optional
                        output_dimensionality=768,  # Optional
                    )
                )
                embedding_dim = len(test_response.embeddings[0].values)
                embedding_status = f"available ({EMBEDDING_MODEL_NAME}) - {embedding_dim}D"
            except:
                embedding_status = f"available ({EMBEDDING_MODEL_NAME}) - but test failed"
        
        return {
            "status": "healthy",
            "firestore": "connected",
            "collections": len(collections),
            "embedding_model": embedding_status,
            "semantic_search": "available" if client else "disabled"
        }
    except Exception as e:
        return {
            "status": "unhealthy",
            "firestore": "disconnected",
            "error": str(e),
            "embedding_model": "unknown"
        }

if __name__ == "__main__":
    import uvicorn
    print(f"🚀 Starting FastAPI server with MCP integration...")
    print("📍 FastAPI docs: http://localhost:8000/docs")
    print("📍 MCP endpoint: http://localhost:8000/mcp-server/mcp")
    print(f"🤖 Using embedding model: {EMBEDDING_MODEL_NAME if client else 'Unavailable'}")
    uvicorn.run(app, host="0.0.0.0", port=8000)