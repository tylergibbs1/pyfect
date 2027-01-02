- A response that an RPC server cannot encode for its connection fails only the call it belongs to.
  Over sockets and HTTP it was sent as a defect of the connection, which failed every call the client
  had running. Code that relied on all of them failing should watch its own call instead.
