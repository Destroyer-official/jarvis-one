import cv2
import numpy as np

# Load the ONNX model
net = cv2.dnn.readNetFromONNX("yolov8n.onnx")
net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

# Pre- and post-processing helpers (borrowed from Ultralytics)
def preprocess(img, size=640):
    h, w = img.shape[:2]
    r = size / max(h, w)
    nh, nw = int(h*r), int(w*r)
    resized = cv2.resize(img, (nw, nh))
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    canvas[:nh, :nw] = resized
    blob = cv2.dnn.blobFromImage(canvas, 1/255.0, (size, size), swapRB=True, crop=False)
    return blob, r, (w - nw)//2, (h - nh)//2

def postprocess(outputs, conf_thr=0.25, iou_thr=0.45):
    # outputs: (1,25200,85) for COCO(80 classes + 5)
    preds = outputs[0]
    boxes = []
    confidences = []
    class_ids = []
    for *box, conf, cls in preds:
        if conf > conf_thr:
            x, y, w, h = box
            boxes.append([x - w/2, y - h/2, w, h])
            confidences.append(float(conf))
            class_ids.append(int(cls))
    idxs = cv2.dnn.NMSBoxes(boxes, confidences, conf_thr, iou_thr)
    return [(boxes[i], confidences[i], class_ids[i]) for i in idxs.flatten()]

# Load class names
with open(cv2.__file__.replace("cv2.cp313-win_amd64.pyd", "data/coco.names")) as f:
    names = [n.strip() for n in f]

# Webcam loop
cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
if not cap.isOpened():
    raise RuntimeError("Cannot open webcam")

while True:
    ret, frame = cap.read()
    if not ret:
        break

    blob, scale, dx, dy = preprocess(frame)
    net.setInput(blob)
    out = net.forward()

    detections = postprocess(out)
    h0, w0 = frame.shape[:2]
    for (box, conf, cls) in detections:
        x, y, w, h = box
        # denormalize to original image
        x = int((x - dx) / scale)
        y = int((y - dy) / scale)
        w = int(w / scale)
        h = int(h / scale)
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0,255,0), 2)
        cv2.putText(frame, f"{names[cls]} {conf:.2f}", (x, y-10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,255,0), 1)

    cv2.imshow("YOLOv8n ONNX", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
