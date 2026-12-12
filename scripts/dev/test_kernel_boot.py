from jarvis_one.core.final_integration import FinalSystemIntegration

i = FinalSystemIntegration()
s = i.integrate_all_components()
print("integrated=", s.is_integrated)
print("modules=", s.integrated_modules, "/", s.total_modules)
print("failed=", s.failed_modules)
