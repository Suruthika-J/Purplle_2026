import logging
import hashlib
import numpy as np

logger = logging.getLogger("pipeline.reid")

class ReIDEngine:
    """
    Handles visitor re-identification to identify return customers (REENTRY)
    and perform cross-camera deduplication.
    Generates feature embeddings for person detections and matches them.
    """
    def __init__(self, similarity_threshold: float = 0.85):
        self.similarity_threshold = similarity_threshold
        # Database of registered visitor signatures: visitor_id -> embedding (vector or signature string)
        self.signature_db = {} 

    def get_embedding(self, frame: np.ndarray, box: list, sim_id: str = None) -> np.ndarray:
        """
        Extracts a feature vector (Re-ID embedding) from the bounding box crop of a frame.
        If sim_id is provided, generates a deterministic simulated vector.
        """
        if sim_id:
            # Deterministic vector based on sim_id hash
            digest = hashlib.md5(sim_id.encode('utf-8')).digest()
            # Convert bytes to a 128-dimensional normalized float array
            random_state = np.random.RandomState(int.from_bytes(digest[:4], byteorder='little'))
            embedding = random_state.randn(128)
            embedding = embedding / np.linalg.norm(embedding)
            return embedding

        # Extract real visual feature: Color histogram from the bounding box crop
        xmin, ymin, xmax, ymax = [max(0, int(c)) for c in box]
        h, w = frame.shape[:2]
        xmin, xmax = min(w, xmin), min(w, xmax)
        ymin, ymax = min(h, ymin), min(h, ymax)
        
        # Safe crop check
        if xmax - xmin > 5 and ymax - ymin > 5:
            crop = frame[ymin:ymax, xmin:xmax]
            # Convert to HSV color space
            import cv2
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            # Calculate 3D histogram for HSV channels
            hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 8, 8], [0, 180, 0, 256, 0, 256])
            # Normalize histogram
            cv2.normalize(hist, hist)
            return hist.flatten()
        
        # Fallback to dummy random embedding
        dummy = np.random.randn(128)
        return dummy / np.linalg.norm(dummy)

    def match_visitor(self, embedding: np.ndarray) -> tuple[str, float]:
        """
        Compares the given embedding against all signatures in signature_db.
        Returns:
            (visitor_id, similarity) if match is found above threshold, otherwise (None, 0.0)
        """
        best_match_id = None
        best_sim = 0.0

        for visitor_id, db_emb in self.signature_db.items():
            # Compute cosine similarity
            if embedding.shape == db_emb.shape:
                dot_product = np.dot(embedding, db_emb)
                norm_a = np.linalg.norm(embedding)
                norm_b = np.linalg.norm(db_emb)
                if norm_a > 0 and norm_b > 0:
                    sim = float(dot_product / (norm_a * norm_b))
                    if sim > best_sim:
                        best_sim = sim
                        best_match_id = visitor_id

        if best_sim >= self.similarity_threshold:
            return best_match_id, best_sim

        return None, 0.0

    def register_visitor(self, visitor_id: str, embedding: np.ndarray):
        """
        Adds/updates a visitor's visual signature in the database.
        """
        self.signature_db[visitor_id] = embedding
        logger.info(f"Registered/updated visual signature for visitor: {visitor_id}")
