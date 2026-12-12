"""
Visual location finder - Shows where buttons actually are on screen with coordinates.
"""

import pyautogui
from PIL import Image, ImageDraw, ImageFont
import logging

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)


def create_coordinate_map():
    """Create a screenshot with coordinate grid overlay."""
    
    logger.info("\n" + "="*70)
    logger.info("📍 COORDINATE MAPPING TOOL")
    logger.info("="*70)
    
    # Take screenshot
    screenshot = pyautogui.screenshot()
    width, height = screenshot.size
    
    logger.info(f"Screen size: {width} x {height}")
    
    # Create copy for drawing
    marked = screenshot.copy()
    draw = ImageDraw.Draw(marked)
    
    # Try to load a font
    try:
        font = ImageFont.truetype("arial.ttf", 12)
    except:
        font = ImageFont.load_default()
    
    # Draw grid with coordinates
    logger.info("Drawing coordinate grid...")
    
    # Vertical lines every 100px
    for x in range(0, width, 100):
        draw.line([(x, 0), (x, height)], fill=(100, 100, 150), width=1)
        if x % 200 == 0:  # Label every 200px
            draw.text((x+5, 10), str(x), fill=(255, 255, 0), font=font)
    
    # Horizontal lines every 100px
    for y in range(0, height, 100):
        draw.line([(0, y), (width, y)], fill=(100, 100, 150), width=1)
        if y % 200 == 0:  # Label every 200px
            draw.text((10, y+5), str(y), fill=(255, 255, 0), font=font)
    
    # Mark common areas
    areas = {
        "Bottom-Right (1720, 930) - (1920, 1080)": (1720, 930, 1920, 1080, (0, 255, 0)),
        "Bottom-Center (860, 980) - (1060, 1080)": (860, 980, 1060, 1080, (0, 255, 255)),
        "Center (810, 465) - (1110, 615)": (810, 465, 1110, 615, (255, 0, 255)),
    }
    
    for label, (x1, y1, x2, y2, color) in areas.items():
        draw.rectangle([(x1, y1), (x2, y2)], outline=color, width=3)
        draw.text((x1+5, y1-20), label, fill=color, font=font)
    
    # Save
    marked.save("coordinate_map.png")
    logger.info("✓ Saved: coordinate_map.png")
    
    # Also create a high-contrast version focusing on bottom-right
    logger.info("\nCreating BOTTOM-RIGHT detail view...")
    bottom_right = screenshot.crop((1620, 880, 1920, 1080))
    marked_br = bottom_right.copy()
    draw_br = ImageDraw.Draw(marked_br)
    
    # Draw pixel coordinates for this region (offset)
    for x in range(0, 300, 50):
        draw_br.line([(x, 0), (x, 200)], fill=(100, 100, 150), width=1)
        actual_x = 1620 + x
        draw_br.text((x+5, 5), f"{actual_x}", fill=(255, 255, 0), font=font)
    
    for y in range(0, 200, 50):
        draw_br.line([(0, y), (300, y)], fill=(100, 100, 150), width=1)
        actual_y = 880 + y
        draw_br.text((5, y+5), f"{actual_y}", fill=(255, 255, 0), font=font)
    
    marked_br.save("bottom_right_detail.png")
    logger.info("✓ Saved: bottom_right_detail.png")
    
    logger.info("\n" + "="*70)
    logger.info("📊 ANALYSIS")
    logger.info("="*70)
    logger.info(f"Total screen: {width}x{height}")
    logger.info("\nZones checked:")
    logger.info(f"  🔵 Bottom-Right:  X: 1720-1920, Y: 930-1080")
    logger.info(f"  🔵 Bottom-Center: X: 860-1060,  Y: 980-1080")
    logger.info(f"  🔵 Center:        X: 810-1110,  Y: 465-615")
    
    logger.info("\n" + "-"*70)
    logger.info("📌 NEXT STEPS:")
    logger.info("-"*70)
    logger.info("\n1. Open 'coordinate_map.png' to see full screen with grid")
    logger.info("2. Open 'bottom_right_detail.png' to see bottom-right zoomed in")
    logger.info("3. Hover over the RETRY button in these images")
    logger.info("4. Note the X and Y coordinates")
    logger.info("5. Tell me the coordinates, for example: 'Retry button is at X=1850, Y=950'")
    logger.info("\nThen I'll click the CORRECT location!")
    logger.info("="*70 + "\n")


def show_colors_in_region(x1, y1, x2, y2):
    """Analyze colors in a specific region."""
    
    screenshot = pyautogui.screenshot()
    region = screenshot.crop((x1, y1, x2, y2))
    
    logger.info(f"\n🎨 COLOR ANALYSIS: Region ({x1}, {y1}) to ({x2}, {y2})")
    logger.info("-" * 50)
    
    pixels = region.load()
    width, height = region.size
    
    # Sample some pixel colors
    samples = []
    for y in range(0, height, 10):
        for x in range(0, width, 10):
            pixel = pixels[x, y]
            if len(pixel) >= 3:
                samples.append(pixel[:3])
    
    if samples:
        logger.info(f"Sample pixel colors (R, G, B):")
        for i, color in enumerate(samples[:10], 1):
            logger.info(f"  {i}. RGB{color}")
    
    region.save("region_analysis.png")
    logger.info("\n✓ Region saved to: region_analysis.png")


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Find exact button coordinates")
    parser.add_argument("--full", action="store_true", help="Create full coordinate map")
    parser.add_argument("--region", nargs=4, type=int, help="Analyze region X1 Y1 X2 Y2")
    parser.add_argument("--bottom-right", action="store_true", help="Analyze bottom-right corner")
    
    args = parser.parse_args()
    
    if args.region:
        show_colors_in_region(args.region[0], args.region[1], args.region[2], args.region[3])
    elif args.bottom_right:
        show_colors_in_region(1620, 880, 1920, 1080)
    else:
        create_coordinate_map()
