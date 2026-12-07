- Less memory churn while idle: the every-30-seconds health check counts the monitors
  without making new objects each time.
