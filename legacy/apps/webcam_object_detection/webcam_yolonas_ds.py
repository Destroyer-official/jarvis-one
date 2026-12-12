#!/usr/bin/env python3

import os
import cv2
import argparse
from ultralytics import YOLO

def main():
    # Parse command-line arguments
    parser = argparse.ArgumentParser(description="YOLOv8 Real-Time Object Detection")
    parser.add_argument("--mode", choices=["fast", "accurate"], required=True, 
                        help="Choose 'fast' for maximum speed or 'accurate' for maximum accuracy")
    args = parser.parse_args()

    # Select model based on mode
    if args.mode == "fast":
        model_name = "yolov8n"  # Nano model for speed
    else:
        model_name = "yolov8x"  # Extra large model for accuracy

    pt_path = f"{model_name}.pt"
    onnx_path = f"{model_name}.onnx"

    # Export to ONNX if not already present
    if not os.path.exists(onnx_path):
        print(f"Exporting {pt_path} to ONNX for optimized inference...")
        model = YOLO(pt_path)
        model.export(format="onnx")
        print(f"Model exported to {onnx_path}")

    # Load the ONNX model
    print(f"Loading {onnx_path} with ONNX Runtime...")
    model = YOLO(onnx_path)

    # Initialize camera
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("ERROR: Could not open camera.")
        return

    print("Running real-time detection. Press 'q' to quit.")
    while True:
        ret, frame = cap.read()
        if not ret:
            print("WARNING: Frame capture failed.")
            break

        # Perform inference
        results = model.predict(frame)

        # Draw bounding boxes and labels
        for box in results[0].boxes:
            x1, y1, x2, y2 = map(int, box.xyxy[0])
            conf = box.conf[0]
            cls = int(box.cls[0])
            label = model.names[cls]
            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(frame, f"{label} {conf:.2f}", (x1, y1 - 5), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)

        # Display the frame
        cv2.imshow(f"YOLOv8 {'Fast' if args.mode == 'fast' else 'Accurate'} Detection", frame)
        if cv2.waitKey(1) & 0xFF == ord('q'):
            break

    # Cleanup
    cap.release()
    cv2.destroyAllWindows()

if __name__ == "__main__":
    main()