# AI Project Collection

This repository is a collection of various AI projects, including chatbots, computer vision applications, and other scripts. The project has been organized into a new structure for better clarity and management.

## Project Structure

```
.
├── apps/                     # Main applications
│   ├── dialogpt_chat/        # DialoGPT based chatbot
│   ├── enhanced_assistant/   # "JARVIS" assistant
│   ├── fast_chat/            # FastChat application
│   ├── mistral_chat/         # Various Mistral-based chatbots
│   ├── phi_1_5_chat/         # Phi-1.5 based chatbot
│   └── webcam_object_detection/ # YOLO based object detection from webcam
│   └── voice_app/            # Voice related applications
├── data/                     # Data files for training and conversations
├── database/                 # Database files
├── models/                   # AI models
├── sandbox/                  # Temporary and experimental scripts
├── scripts/                  # Utility scripts
│   ├── conversion/           # Model conversion scripts
│   ├── download/             # Model download scripts
│   └── training/             # Training scripts
├── src/                      # Source code
│   └── utils/                # Shared utility files
├── pyvenv.cfg                # Virtual environment configuration
├── README.md                 # This file
├── requirements_gguf.txt     # Python requirements for GGUF models
├── requirements_transformers.txt # Python requirements for Transformers models
└── requirements.txt          # Main Python requirements
```

## Applications

This project contains several standalone applications. Here's a brief overview of each:

### DialoGPT Chatbot
- **Location:** `apps/dialogpt_chat/`
- **Description:** A chatbot based on Microsoft's DialoGPT model.
- **To Run:** 
  ```bash
  python apps/dialogpt_chat/chatbot.py
  ```
  or for the API:
  ```bash
  python apps/dialogpt_chat/chatbot_api.py
  ```

### Enhanced Assistant (JARVIS)
- **Location:** `apps/enhanced_assistant/`
- **Description:** A more advanced assistant with a "JARVIS" persona, using a database for memory.
- **To Run:** 
  ```bash
  python apps/enhanced_assistant/enhanced_assistant.py
  ```

### Phi-1.5 Chatbot
- **Location:** `apps/phi_1_5_chat/`
- **Description:** A chatbot using the Phi-1.5 model.
- **To Run:** 
  ```bash
  python apps/phi_1_5_chat/main.py
  ```

### Mistral Chatbots
- **Location:** `apps/mistral_chat/`
- **Description:** A collection of various chatbots based on Mistral models. You may need to inspect the individual scripts to determine how to run them.

### Webcam Object Detection
- **Location:** `apps/webcam_object_detection/`
- **Description:** Applications that use YOLO models for object detection from a webcam feed.
- **To Run:** 
  ```bash
  # For YOLOv8
  python apps/webcam_object_detection/webcam_yolov8n.py
  
  # For YOLONAS
  python apps/webcam_object_detection/webcam_yolonas_ds.py
  ```

## Requirements

The Python requirements are separated into multiple files. You may need to install one or more of them depending on which application you want to run.

- `requirements.txt`: Base requirements.
- `requirements_gguf.txt`: Additional requirements for GGUF models.
- `requirements_transformers.txt`: Additional requirements for Hugging Face Transformers models.

Install the necessary requirements using pip:
```bash
pip install -r requirements.txt
``` 