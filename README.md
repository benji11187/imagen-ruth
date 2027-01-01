# 2.5D Isometric Rocket & Lander Simulator

A Python & Raylib (`pyray`) 2.5D isometric spaceflight simulation with custom GLSL Z-buffer depth sorting, multi-threaded stereo audio synthesis, and an autonomous landing computer.

## Features
- **Drag-and-Drop Hangar:** Swap between **Quad-Leg Heavy Lander** (SpaceX Methalox) and **Orbital Shuttle Heavy** (NASA Hydrolox + SRBs).
- **2.5D Depth Sorting & Rooftop Landings:** Custom GLSL `gl_FragDepth` shader, landable buildings, drop-laser sight, and live radar minimap.
- **Predictive Parabolic Arc:** Real-time ballistic touchdown trajectory and impact speed predictor.
- **Flame-Ball Re-Entry & Auto-Land:** High-altitude plasma heating (>450m) and suicide-burn override.

## Controls
- **Drag Hangar -> Pad:** Swap rocket | **Left Click Map/Radar:** Set target
- **SPACE / SHIFT / CTRL / X:** Throttle | **WASD / Arrows:** Tilt
- **G:** Gear | **T:** SAS | **C:** Auto-Land | **V:** Auto-Pad Steer | **M:** Mute | **R:** Reset

## Installation & Run

1. **Clone the repository:**
   `git clone https://github.com && cd imagen-ruth`

2. **Create & activate a virtual environment:**
   - **Linux / macOS:** `python3 -m venv .venv && source .venv/bin/activate`
   - **Windows (PowerShell):** `python -m venv .venv; .venv\Scripts\Activate.ps1`

3. **Install dependencies & launch:**
   `pip install -r requirements.txt && python3 iso_demo.py`
