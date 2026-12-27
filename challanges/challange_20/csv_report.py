def summarize_sales(csv_path):
    region_totals = {}
    product_revenue = {}
    
    with open(csv_path, 'r') as f:
        lines = f.readlines()
    
    header = lines[0].strip().split(',')
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.strip().split(',')
        if len(parts) != len(header):
            continue
        region = parts[0]
        product = parts[1]
        qty = float(parts[2])
        price = float(parts[3])
        
        region_totals[region] = region_totals.get(region, 0) + qty * price
        product_revenue[product] = product_revenue.get(product, 0) + qty * price
    
    top_product = max(product_revenue, key=product_revenue.get) if product_revenue else None
    
    return {
        "region_totals": region_totals,
        "top_product": top_product
    }
