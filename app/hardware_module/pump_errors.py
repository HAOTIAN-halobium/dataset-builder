"""Carry unfinished construction cleanup to the existing lifecycle owner."""


class PumpConstructionError(RuntimeError):
    def __init__(self, message, controller):
        super().__init__(message)
        self.pending_pressure_controller = controller
