import time
from chatbot import DialogGPTChatbot

class ChatbotAPI:
    """Professional API for the optimized DialoGPT chatbot.
    
    This API provides a clean interface to the chatbot functionality, 
    with performance metrics and error handling.
    """
    
    def __init__(self):
        """Initialize the chatbot API."""
        self.chatbot = DialogGPTChatbot()
        self.response_times = []
        self.total_interactions = 0
    
    def get_response(self, user_input):
        """Get a response from the chatbot with performance metrics.
        
        Args:
            user_input (str): The user's message
            
        Returns:
            dict: Response data including the bot's reply and performance metrics
        """
        if not isinstance(user_input, str):
            return {
                "success": False,
                "error": "Input must be a string",
                "response": None
            }
            
        try:
            # Track performance
            start_time = time.time()
            response = self.chatbot.generate_response(user_input)
            end_time = time.time()
            
            # Calculate response time
            response_time = end_time - start_time
            self.response_times.append(response_time)
            self.total_interactions += 1
            
            # Calculate performance metrics
            avg_time = sum(self.response_times) / len(self.response_times)
            
            return {
                "success": True,
                "response": response,
                "metrics": {
                    "response_time_seconds": round(response_time, 4),
                    "average_response_time": round(avg_time, 4),
                    "total_interactions": self.total_interactions
                }
            }
            
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "response": "An error occurred while generating a response."
            }
    
    def reset_conversation(self):
        """Reset the conversation history.
        
        Returns:
            dict: Status information
        """
        try:
            self.chatbot.reset_conversation()
            return {
                "success": True,
                "message": "Conversation history cleared successfully"
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "message": "Failed to reset conversation"
            }
    
    def get_performance_stats(self):
        """Get detailed performance statistics.
        
        Returns:
            dict: Performance metrics
        """
        if not self.response_times:
            return {
                "success": True,
                "message": "No interactions recorded yet",
                "metrics": None
            }
            
        response_times = self.response_times.copy()
        return {
            "success": True,
            "metrics": {
                "total_interactions": self.total_interactions,
                "average_response_time": round(sum(response_times) / len(response_times), 4),
                "fastest_response": round(min(response_times), 4),
                "slowest_response": round(max(response_times), 4),
                "recent_average": round(sum(response_times[-5:]) / min(5, len(response_times)), 4) if response_times else 0
            }
        }


# Example usage
if __name__ == "__main__":
    print("\n=== DialoGPT Chatbot API ===\n")
    print("Initializing chatbot API...")
    
    api = ChatbotAPI()
    print("\nAPI ready! Type 'exit' to quit, 'reset' to clear history, or 'stats' to view performance.\n")
    
    while True:
        try:
            user_input = input("You: ")
            
            if user_input.lower() in ["exit", "quit", "bye"]:
                print("Shutting down API...")
                break
                
            elif user_input.lower() == "reset":
                result = api.reset_conversation()
                print(f"System: {result['message']}")
                continue
                
            elif user_input.lower() == "stats":
                stats = api.get_performance_stats()
                if stats["metrics"]:
                    metrics = stats["metrics"]
                    print("\n=== Performance Statistics ===")
                    print(f"Total interactions: {metrics['total_interactions']}")
                    print(f"Average response time: {metrics['average_response_time']} seconds")
                    print(f"Fastest response: {metrics['fastest_response']} seconds")
                    print(f"Slowest response: {metrics['slowest_response']} seconds")
                    print(f"Recent average (last 5): {metrics['recent_average']} seconds")
                    print("=============================\n")
                else:
                    print("No interactions recorded yet.")
                continue
                
            result = api.get_response(user_input)
            
            if result["success"]:
                print(f"Bot: {result['response']}")
                print(f"Response time: {result['metrics']['response_time_seconds']} seconds")
            else:
                print(f"Error: {result['error']}")
                
        except KeyboardInterrupt:
            print("\nExiting...")
            break
        except Exception as e:
            print(f"Unexpected error: {e}") 

