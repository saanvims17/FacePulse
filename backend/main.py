"""FastAPI application for the FacePulse YOLO → ArcFace → FAISS pipeline."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

# On macOS, PyTorch/Ultralytics and FAISS may load separate OpenMP runtimes.
# This keeps the local prototype process alive; production deployments should
# use a single, container-managed OpenMP runtime instead.
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from ultralytics import YOLO

from backend.auth import router as auth_router
from backend.classroom_routes import router as classroom_router
from backend.enrollment_routes import get_face_pipeline, router as enrollment_router
from backend.platform_database import initialize_platform_database, platform_database_configured
from backend.face_embedding import FaceEmbeddingModel

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = PROJECT_ROOT / "models" / "best.pt"
RECOGNITION_THRESHOLD = float(os.getenv("RECOGNITION_THRESHOLD", "0.60"))
YOLO_CONFIDENCE = float(os.getenv("YOLO_CONFIDENCE", "0.50"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not platform_database_configured():
        raise RuntimeError("Set DATABASE_URL (PostgreSQL, or sqlite:///facepulse.db for a local demo).")
    initialize_platform_database()
    if not MODEL_PATH.exists():
        raise RuntimeError(f"FacePulse YOLO model is missing: {MODEL_PATH}")
    app.state.detector = YOLO(str(MODEL_PATH))
    app.state.face_model = FaceEmbeddingModel()
    logger.info("FacePulse ready")
    yield


app = FastAPI(
    title="FacePulse API",
    description="AI-powered classroom attendance system",
    version="1.2.0",
    lifespan=lifespan,
)

app.include_router(auth_router)
app.include_router(classroom_router)
app.include_router(enrollment_router)

origins = os.getenv("CORS_ORIGINS", "http://127.0.0.1:5500,http://localhost:5500").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _decode_upload(image_bytes: bytes) -> np.ndarray:
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Image file is empty.")
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=400, detail="Invalid image.")
    return image


def _detect_faces(image: np.ndarray) -> list[dict]:
    """Detect all usable faces using the supplied fine-tuned YOLO model."""
    result = app.state.detector(image, conf=YOLO_CONFIDENCE, verbose=False)[0]
    faces = []
    for box in result.boxes:
        x1, y1, x2, y2 = box.xyxy[0].cpu().numpy().astype(int)
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)
        crop = image[y1:y2, x1:x2]
        if crop.size:
            faces.append({
                "crop": crop,
                "bounding_box": [int(x1), int(y1), int(x2), int(y2)],
                "detection_confidence": float(box.conf[0].item()),
            })
    return faces


class FacePipeline:
    """YOLO detection followed by ArcFace embedding, for exactly one face."""
    threshold = RECOGNITION_THRESHOLD

    def embed(self, image_bytes: bytes) -> np.ndarray:
        faces = _detect_faces(_decode_upload(image_bytes))
        if len(faces) != 1:
            raise HTTPException(400, "Keep exactly one face clearly in view.")
        try:
            embedding = app.state.face_model.get_embedding_from_crop(faces[0]["crop"])
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        if embedding is None:
            raise HTTPException(400, "Could not read the face. Try better lighting.")
        return embedding


app.dependency_overrides[get_face_pipeline] = FacePipeline


@app.get("/")
def home():
    return {"message": "FacePulse API is running", "app": "/app/login.html", "docs": "/docs"}


@app.get("/health")
def health():
    return {"status": "healthy", "model": MODEL_PATH.name}


app.mount("/app", StaticFiles(directory=PROJECT_ROOT / "frontend", html=True), name="app")
